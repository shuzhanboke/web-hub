/**
 * DeepSeek Harness 客户端半区：输入框上方加一个入口按钮。
 * 点击后用宿主自带的右侧栏浏览器打开本机 Web Hub 管理台，不自行嵌入 iframe。
 */
window.__ModuleLoader__.load({
  id: 'dsh-web-hub',
  factory(require) {
    const React = require('react')
    const h = React.createElement

    const buttonStyle = {
      display: 'inline-flex',
      alignItems: 'center',
      gap: '6px',
      height: '28px',
      padding: '0 10px',
      borderRadius: '999px',
      border: '1px solid var(--dsw-alias-border-l2)',
      background: 'var(--dsw-alias-bg-layer-1)',
      color: 'var(--dsw-alias-label-secondary)',
      font: 'inherit',
      fontSize: '12px',
      lineHeight: 1,
      cursor: 'pointer',
    }

    /** 输入框上方的入口按钮。 */
    function WebHubButton(props) {
      return h(
        'button',
        {
          type: 'button',
          onClick: props.onOpen,
          title: '打开 Web Hub 管理台',
          'aria-label': '打开 Web Hub 管理台',
          style: buttonStyle,
        },
        h(
          'svg',
          { viewBox: '0 0 16 16', width: 14, height: 14, 'aria-hidden': true, fill: 'none' },
          h('circle', { cx: 8, cy: 8, r: 2, fill: 'currentColor' }),
          h('circle', { cx: 8, cy: 2.4, r: 1.5, stroke: 'currentColor', strokeWidth: 1.2 }),
          h('circle', { cx: 8, cy: 13.6, r: 1.5, stroke: 'currentColor', strokeWidth: 1.2 }),
          h('circle', { cx: 2.4, cy: 8, r: 1.5, stroke: 'currentColor', strokeWidth: 1.2 }),
          h('circle', { cx: 13.6, cy: 8, r: 1.5, stroke: 'currentColor', strokeWidth: 1.2 }),
          h('path', { d: 'M8 3.9v2.2M8 9.9v2.2M3.9 8h2.2M9.9 8h2.2', stroke: 'currentColor', strokeWidth: 1.2 }),
        ),
        h('span', null, 'Web Hub'),
      )
    }

    return {
      inject: ['slots', 'sidebarRight'],
      apply(ctx) {
        /** 用宿主侧栏浏览器打开管理台，保留宿主主题与导航历史。 */
        const openConsole = () => {
          const url = 'http://127.0.0.1:8300/'
          try {
            ctx.sidebarRight.openTab('browser', { params: { url } })
          } catch (error) {
            // 右侧栏浏览器被停用时退回系统浏览器，避免按钮完全失效
            console.warn('[web-hub] 右侧栏浏览器不可用，改用系统浏览器打开。', error)
            window.open(url, '_blank', 'noopener')
          }
        }
        ctx.slots.inject('conversation.composer.dock', () =>
          ctx.slots.register(
            {
              name: 'conversation.composer.dock',
              id: 'dsh-web-hub',
              order: 40,
            },
            () => h(WebHubButton, { onOpen: openConsole }),
          ),
        )
      },
    }
  },
})
