!include "LogicLib.nsh"
!define SELP_STOP_ID 0

; Persistent stage diagnostics, including failures inside the old uninstaller.
!macro selpLog MESSAGE
  Push $R2
  FileOpen $R2 "$TEMP\Selp-Agent-install.log" a
  FileWrite $R2 "${MESSAGE}$\r$\n"
  FileClose $R2
  Pop $R2
!macroend

!macro selpStopInstallation DIRECTORY
  !define /redef /math SELP_STOP_ID ${SELP_STOP_ID} + 1
  !define SELP_STOP_LABEL "selp_stop_retry_${SELP_STOP_ID}"
  Push $R0
  Push $R1
  InitPluginsDir
  File /oname=$PLUGINSDIR\selp-stop-installed-app.ps1 "${PROJECT_DIR}\scripts\stop-installed-app.ps1"
  ${SELP_STOP_LABEL}:
    DetailPrint "Stopping the previous Selp Agent installation..."
    nsExec::ExecToStack /TIMEOUT=60000 '"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$PLUGINSDIR\selp-stop-installed-app.ps1" -InstallDir "${DIRECTORY}" -AppExecutable "${APP_EXECUTABLE_FILENAME}" -UninstallerExecutable "${UNINSTALL_FILENAME}" -CheckFiles'
    Pop $R0
    Pop $R1
    ${If} $R0 != 0
      DetailPrint "$R1"
      MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "旧版退出或文件占用检查失败：$\r$\n$R1$\r$\n详细日志：$TEMP\Selp-Agent-install.log" /SD IDCANCEL IDRETRY ${SELP_STOP_LABEL}
      SetErrorLevel 2
      Quit
    ${EndIf}
  Pop $R1
  Pop $R0
  ClearErrors
  !undef SELP_STOP_LABEL
!macroend

!macro customCheckAppRunning
  !insertmacro selpStopInstallation "$INSTDIR"
!macroend
