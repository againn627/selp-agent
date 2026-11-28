!include "LogicLib.nsh"

; Used before both upgrade and uninstall. Stop only this installation, including
; its PyInstaller backend, before electron-builder removes/replaces its files.
!macro customCheckAppRunning
  InitPluginsDir
  File /oname=$PLUGINSDIR\selp-stop-installed-app.ps1 "${PROJECT_DIR}\scripts\stop-installed-app.ps1"
  selp_stop_retry:
    DetailPrint "Stopping the previous Selp Agent installation..."
    nsExec::ExecToStack /TIMEOUT=30000 '"$PowerShellPath" -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$PLUGINSDIR\selp-stop-installed-app.ps1" -InstallDir "$INSTDIR" -AppExecutable "${APP_EXECUTABLE_FILENAME}"'
    Pop $R0
    Pop $R1
    ${If} $R0 != 0
      DetailPrint "$R1"
      MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "无法退出旧版 Selp Agent 或释放后台进程。请从托盘退出程序；如果旧程序以管理员身份运行，请使用相同权限运行安装器，然后重试。" /SD IDCANCEL IDRETRY selp_stop_retry
      Quit
    ${EndIf}
!macroend
