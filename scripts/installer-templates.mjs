import { readFile, writeFile } from 'node:fs/promises'
import path from 'node:path'

// These two upstream paths otherwise report every uninstall/copy failure as
// "app cannot be closed". Keep the changes bounded and fail on upstream drift.
export function patchInstallerTemplate(name, input) {
  const source = input.replace(/\r\n/g, '\n')
  const marker = '; Selp installer file-retry v2'
  if (source.includes(marker)) return input
  const replace = (text, needle, replacement) => {
    if (!text.includes(needle)) throw new Error(`NSIS template changed: ${name}`)
    return text.replace(needle, replacement)
  }
  if (source.includes('; Selp installer file-retry v1')) {
    const updated = source.replace('; Selp installer file-retry v1', marker)
    if (name === 'extractAppPackage.nsh') return updated
    if (name === 'installUtil.nsh') return replace(updated,
      '    ResetUninstallAttempts:\n      StrCpy $R5 0\n      Return',
      '    ResetUninstallAttempts:\n      StrCpy $R5 0\n      Goto OneMoreAttempt')
    throw new Error(`Unknown NSIS template: ${name}`)
  }
  if (name === 'installUtil.nsh') {
    let result = replace(source, '  # Retry counter\n  StrCpy $R5 0',
      `${marker}\n  !insertmacro selpStopInstallation "$installationDir"\n  # Retry counter\n  StrCpy $R5 0`)
    result = replace(result, '${if} $R5 > 5', '${if} $R5 > 30')
    result = replace(result,
      '      MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "$(appCannotBeClosed)" /SD IDCANCEL IDRETRY OneMoreAttempt\n      Return',
      '      !insertmacro selpLog "Old uninstall failed: dir=$installationDir exit=$R0"\n' +
      '      MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "旧版本卸载失败（退出码 $R0）。$\\r$\\n安装目录：$installationDir$\\r$\\n日志：$TEMP\\Selp-Agent-install.log" /SD IDCANCEL IDRETRY ResetUninstallAttempts\n' +
      '      SetErrorLevel 2\n      Quit\n    ResetUninstallAttempts:\n      StrCpy $R5 0\n      Goto OneMoreAttempt')
    result = replace(result, '  OneMoreAttempt:\n    ExecWait', '  OneMoreAttempt:\n    ClearErrors\n    ExecWait')
    result = replace(result, '      ExecWait \'"$uninstallerFileName"', '      ClearErrors\n      ExecWait \'"$uninstallerFileName"')
    result = replace(result, '    Sleep 1000\n    Goto UninstallLoop',
      '    !insertmacro selpLog "Old uninstall retry: dir=$installationDir exit=$R0 attempt=$R5"\n    Sleep 1000\n    Goto UninstallLoop')
    return result
  }
  if (name === 'extractAppPackage.nsh') {
    const start = source.indexOf('  # Retry counter\n  StrCpy $R1 0')
    const end = source.indexOf('  DoneExtract7za:', start)
    if (start < 0 || end < 0) throw new Error(`NSIS template changed: ${name}`)
    return source.slice(0, start) + `${marker}
  StrCpy $R1 0
  LoopExtract7za:
    IntOp $R1 $R1 + 1
    ClearErrors
    CopyFiles /SILENT "$PLUGINSDIR\\7z-out\\*" $OUTDIR
    IfErrors 0 DoneExtract7za
    !insertmacro selpLog "File copy failed: dir=$OUTDIR attempt=$R1"
    \${if} $R1 < 30
      Sleep 1000
      Goto LoopExtract7za
    \${endif}
    MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "安装文件复制失败，可能存在文件占用或权限限制。$\\r$\\n目录：$OUTDIR$\\r$\\n日志：$TEMP\\Selp-Agent-install.log" /SD IDCANCEL IDRETRY RetryExtract7za
    SetErrorLevel 2
    Quit
  RetryExtract7za:
    !insertmacro selpStopInstallation "$OUTDIR"
    StrCpy $R1 0
    Goto LoopExtract7za

` + source.slice(end)
  }
  throw new Error(`Unknown NSIS template: ${name}`)
}

export async function patchInstallerTemplates(projectRoot) {
  for (const name of ['installUtil.nsh', 'extractAppPackage.nsh']) {
    const file = path.join(projectRoot, 'node_modules/app-builder-lib/templates/nsis/include', name)
    const source = await readFile(file, 'utf8')
    const result = patchInstallerTemplate(name, source)
    if (source !== result) await writeFile(file, result, 'utf8')
  }
}
