; WebHub single-file self-extracting launcher (NSIS Unicode)
; Extracts the onedir build to an ASCII user path, then starts it.
; Each build passes a new APPVER so double-clicking never reuses an old cached copy.
Unicode true
Name "WebHub"
OutFile "WebHub.exe"
RequestExecutionLevel user
SilentInstall silent
SetCompressor zlib

!ifndef APPVER
  !define APPVER "1.0.0"
!endif

Section "WebHub"
  System::Call 'Kernel32::SetEnvironmentVariableW(w "WEBHUB_HOME", w "$EXEDIR")'

  SetOutPath "$TEMP\WebHubPortable\app-${APPVER}"
  IfFileExists "$TEMP\WebHubPortable\app-${APPVER}\.ready" launch
  File /r "dist-onedir\WebHub\*.*"
  WriteINIStr "$TEMP\WebHubPortable\app-${APPVER}\.ready" WebHub Version "${APPVER}"

launch:
  Exec '"$TEMP\WebHubPortable\app-${APPVER}\WebHub.exe"'
SectionEnd
