/**
 * DeepSeek Harness 宿主半区：守护 web-hub 本地服务。
 *
 * 插件启用时通过 ctx.subprocess 启动随包携带的 WebHub.exe（无浏览器模式），
 * 轮询 /api/health 确认可用；插件卸载时先停掉自己启动的隧道，再结束整个进程树。
 * 如果本机已经有 WebHub 在运行，则直接复用，不接管、不停止它。
 */
import { statSync } from 'node:fs'
import { dirname, isAbsolute, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import http from 'node:http'
import net from 'node:net'

const PLUGIN_ROOT = dirname(fileURLToPath(import.meta.url))
const DEFAULT_PORT = 8300
const HEALTH_PATH = '/api/health'
const TUNNELS_PATH = '/api/tunnels'

/** 声明依赖的宿主服务；没有 subprocess 服务时插件保持不激活。 */
export const inject = ['subprocess']

/**
 * 把补丁里的原始配置整理成带默认值的设置。
 * 管理台端口固定为 8300，与客户端按钮里的地址保持一致，避免配置改端口后页面打不开。
 */
function normalizeConfig(config) {
  const raw = config && typeof config === 'object' ? config : {}
  return {
    port: DEFAULT_PORT,
    executable: String(raw.executable || 'vendor/server/WebHub.exe'),
    home: String(raw.home || dirname(PLUGIN_ROOT)),
    autoStart: raw.autoStart !== false,
    stopOnUnload: raw.stopOnUnload !== false,
    startupTimeoutMs: Number(raw.startupTimeoutMs) || 25000,
  }
}

/** 在插件目录内解析后端可执行文件，允许填写绝对路径。 */
function resolveExecutable(settings) {
  const candidates = [settings.executable, 'vendor/server/WebHub.exe', 'vendor/WebHub.exe']
  for (const item of candidates) {
    if (!item) continue
    const candidate = isAbsolute(item) ? item : resolve(PLUGIN_ROOT, item)
    try {
      if (statSync(candidate).isFile()) return candidate
    } catch {
      // 继续尝试下一个候选路径
    }
  }
  return ''
}

/** 用 Node 原生 http 访问本机接口，返回解析后的 JSON。 */
function requestJson(port, path, method = 'GET', timeout = 1500) {
  return new Promise((resolvePromise, rejectPromise) => {
    const request = http.request(
      { host: '127.0.0.1', port, path, method, timeout, headers: { 'Content-Length': 0 } },
      response => {
        const chunks = []
        response.on('data', chunk => chunks.push(chunk))
        response.on('end', () => {
          const text = Buffer.concat(chunks).toString('utf8')
          if (!response.statusCode || response.statusCode < 200 || response.statusCode >= 300) {
            rejectPromise(new Error(`HTTP ${response.statusCode}: ${text.slice(0, 200)}`))
            return
          }
          try {
            resolvePromise(JSON.parse(text))
          } catch (error) {
            rejectPromise(new Error(`返回内容不是 JSON：${String(error)}`))
          }
        })
      },
    )
    request.on('timeout', () => request.destroy(new Error('请求超时')))
    request.on('error', rejectPromise)
    request.end()
  })
}

/** 判断端口上是否已经有程序在监听（用来避免与别的软件抢端口）。 */
function isPortOpen(port) {
  return new Promise(resolvePromise => {
    let settled = false
    const finish = value => {
      if (settled) return
      settled = true
      socket.destroy()
      resolvePromise(value)
    }
    const socket = net.connect({ host: '127.0.0.1', port })
    socket.setTimeout(700)
    socket.once('connect', () => finish(true))
    socket.once('timeout', () => finish(false))
    socket.once('error', () => finish(false))
  })
}

/** 检查 /api/health 是否来自 WebHub。 */
async function isHealthy(port) {
  try {
    const data = await requestJson(port, HEALTH_PATH, 'GET', 1200)
    return Boolean(data && data.ok && data.name === 'WebHub')
  } catch {
    return false
  }
}

/** 在限定时间内等待服务就绪。 */
async function waitForHealth(port, timeoutMs, isDisposed) {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    if (isDisposed()) return false
    if (await isHealthy(port)) return true
    await new Promise(resolvePromise => setTimeout(resolvePromise, 400))
  }
  return false
}

/** 取进程输出末尾，用于把失败原因写进日志。 */
function outputTail(handle, limit = 2000) {
  try {
    const stdout = handle.collected.stdout?.readFrom(0).text || ''
    const stderr = handle.collected.stderr?.readFrom(0).text || ''
    return (stdout + stderr).slice(-limit)
  } catch {
    return ''
  }
}

/** 停止当前由 WebHub 管理的活动隧道，避免插件卸载后公网地址继续暴露。 */
async function stopActiveTunnels(port) {
  try {
    const data = await requestJson(port, TUNNELS_PATH, 'GET', 1500)
    const active = (data.tunnels || []).filter(item =>
      ['starting', 'online', 'stopping'].includes(item.status))
    for (const item of active) {
      try {
        await requestJson(port, `${TUNNELS_PATH}/${encodeURIComponent(item.id)}/stop`, 'POST', 2000)
      } catch {
        // 单条隧道停止失败不阻塞其余清理
      }
    }
  } catch {
    // 服务已不可达时无需继续
  }
}

/**
 * 插件入口：启动并守护本地服务。
 * @param {object} ctx Cordis 上下文
 * @param {object} config 补丁行里的配置
 */
export function apply(ctx, config) {
  const settings = normalizeConfig(config)
  if (!settings.autoStart) return

  ctx.effect(() => {
    let disposed = false
    let owned = false
    let handle = null

    /** 结束由本插件启动的服务，并尽量先停掉隧道。 */
    const shutdown = async () => {
      if (!owned || !handle) return
      owned = false
      await stopActiveTunnels(settings.port)
      try {
        handle.terminate()
      } catch {
        // 进程可能已自行退出
      }
      const controller = new AbortController()
      const timer = setTimeout(() => controller.abort(), 8000)
      try {
        await handle.waitForExit(controller.signal)
      } catch {
        // 无法确认退出时留给系统回收
      } finally {
        clearTimeout(timer)
      }
      handle = null
    }

    /** 复用已有实例，或在端口空闲时启动随包后端。 */
    const boot = async () => {
      if (await isHealthy(settings.port)) {
        console.info(`[web-hub] 已复用运行中的管理台：http://127.0.0.1:${settings.port}/`)
        return
      }
      if (disposed) return
      if (await isPortOpen(settings.port)) {
        console.warn(`[web-hub] 端口 ${settings.port} 已被其他程序占用，未启动后端。`)
        return
      }
      const executable = resolveExecutable(settings)
      if (!executable) {
        console.warn('[web-hub] 未找到 WebHub.exe，请检查插件里的 vendor/server 或 config.executable。')
        return
      }
      try {
        handle = ctx.subprocess.spawn({
          argv: [executable, '--no-browser', '--port', String(settings.port)],
          cwd: dirname(executable),
          stdio: {
            stdin: 'ignore',
            stdout: { maxBytes: 64 * 1024 },
            stderr: { maxBytes: 64 * 1024 },
          },
          graceMs: 5000,
          env: { WEBHUB_NO_BROWSER: '1', WEBHUB_HOME: settings.home },
        })
        owned = true
      } catch (error) {
        console.error(`[web-hub] 启动后端失败：${String(error)}`)
        return
      }
      handle.done.then(outcome => {
        if (disposed) return
        const tail = outputTail(handle)
        console.warn(`[web-hub] 后端已退出：${JSON.stringify(outcome)}${tail ? `\n${tail}` : ''}`)
      }).catch(error => {
        if (!disposed) console.error(`[web-hub] 后端运行异常：${String(error)}`)
      })
      const ready = await waitForHealth(settings.port, settings.startupTimeoutMs, () => disposed)
      if (!ready && !disposed) {
        console.error('[web-hub] 后端启动超时，已停止。')
        await shutdown()
      }
    }

    boot().catch(error => console.error(`[web-hub] 初始化失败：${String(error)}`))

    return () => {
      disposed = true
      if (settings.stopOnUnload) shutdown().catch(() => {})
    }
  }, 'web-hub: local service')
}
