Unicode true
RequestExecutionLevel user
!ifdef ONLINE
SetCompressor /SOLID zlib
!else
SetCompressor /SOLID lzma
!endif

!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "x64.nsh"

Name "WindowLink"
OutFile "${OUTPUT}"
InstallDir "$LOCALAPPDATA\WindowLink"
InstallDirRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WindowLink" "InstallLocation"
VIProductVersion "${VERSION}.0"
VIAddVersionKey "ProductName" "WindowLink"
VIAddVersionKey "FileDescription" "WindowLink Setup"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "LegalCopyright" "WindowLink"

!define MUI_ICON "${PAYLOAD}\windowlink\assets\windowlink.ico"
!define MUI_FINISHPAGE_RUN "$INSTDIR\.venv\Scripts\WindowLink.exe"
!define MUI_FINISHPAGE_RUN_PARAMETERS "--show"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"
!insertmacro MUI_LANGUAGE "English"

Var StagedRuntime
Var StagedSource

Function .onInit
    ${IfNot} ${RunningX64}
        MessageBox MB_ICONSTOP "此安装包需要 64 位 Windows。"
        Abort
    ${EndIf}
FunctionEnd

Section
    SetShellVarContext current
    ${If} ${FileExists} "$INSTDIR\.windowlink-update\*.*"
        MessageBox MB_ICONSTOP "发现未完成的 WindowLink 更新。请先保留 .windowlink-update 中的备份。"
        SetErrorLevel 2
        Abort
    ${EndIf}
    ${If} ${FileExists} "$INSTDIR\windowlink\*.*"
    ${OrIf} ${FileExists} "$INSTDIR\.venv\*.*"
        ${IfNot} ${FileExists} "$INSTDIR\windowlink\install_desktop.py"
            MessageBox MB_ICONSTOP "安装目录内有其它文件，请选择专用的 WindowLink 目录。"
            SetErrorLevel 2
            Abort
        ${EndIf}
    ${EndIf}

    SetOutPath "$INSTDIR\.windowlink-update\new"
    File /r "${PAYLOAD}\*"
!ifdef ONLINE
    InitPluginsDir
    SetOutPath "$PLUGINSDIR\online"
    File "${ONLINE}\prepare-windows.ps1"
    File "${ONLINE}\windows-x64.json"
    File "${ONLINE}\install_wheels.py"
    DetailPrint "正在从 Python 官方及 PyPI 下载并校验运行环境…"
    nsExec::ExecToLog '"$WINDIR\Sysnative\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$OUTDIR\prepare-windows.ps1" -Stage "$INSTDIR\.windowlink-update\new"'
    Pop $0
    ${If} $0 != 0
        SetOutPath "$INSTDIR"
        RMDir /r "$INSTDIR\.windowlink-update"
        MessageBox MB_ICONSTOP "下载或验证运行环境失败。请检查网络并重试，详情见安装日志。" /SD IDOK
        SetErrorLevel 2
        Abort
    ${EndIf}
    SetOutPath "$INSTDIR\.windowlink-update\new"
!endif
    ExecWait '"$OUTDIR\.venv\Scripts\WindowLink.exe" --check-runtime' $0
    SetOutPath "$INSTDIR"
    ${If} $0 != 0
        RMDir /r "$INSTDIR\.windowlink-update"
        MessageBox MB_ICONSTOP "安装包运行时验证失败。"
        SetErrorLevel 2
        Abort
    ${EndIf}
    ${If} ${FileExists} "$INSTDIR\.venv\*.*"
        ClearErrors
        Rename "$INSTDIR\.venv" "$INSTDIR\.windowlink-update\old-runtime"
        IfErrors rollback
    ${EndIf}
    ${If} ${FileExists} "$INSTDIR\windowlink\*.*"
        ClearErrors
        Rename "$INSTDIR\windowlink" "$INSTDIR\.windowlink-update\old-source"
        IfErrors rollback
    ${EndIf}
    ClearErrors
    Rename "$INSTDIR\.windowlink-update\new\.venv" "$INSTDIR\.venv"
    IfErrors rollback
    StrCpy $StagedRuntime 1
    Rename "$INSTDIR\.windowlink-update\new\windowlink" "$INSTDIR\windowlink"
    IfErrors rollback
    StrCpy $StagedSource 1

    nsExec::ExecToStack '"$INSTDIR\.venv\Scripts\python.exe" -m windowlink.install_desktop --shortcuts-only'
    Pop $0
    Pop $1
    ${If} $0 != 0
        DetailPrint "$1"
        Goto rollback
    ${EndIf}
    RMDir /r "$INSTDIR\.windowlink-update"
    WriteUninstaller "$INSTDIR\Uninstall.exe"
    WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WindowLink" "DisplayName" "WindowLink"
    WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WindowLink" "DisplayVersion" "${VERSION}"
    WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WindowLink" "DisplayIcon" "$INSTDIR\.venv\Scripts\WindowLink.exe"
    WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WindowLink" "InstallLocation" "$INSTDIR"
    WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WindowLink" "UninstallString" '"$INSTDIR\Uninstall.exe"'
    WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WindowLink" "NoModify" 1
    WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WindowLink" "NoRepair" 1
    Goto done

    rollback:
        ${If} $StagedRuntime == 1
            RMDir /r "$INSTDIR\.venv"
        ${EndIf}
        ${If} $StagedSource == 1
            RMDir /r "$INSTDIR\windowlink"
        ${EndIf}
        ${If} ${FileExists} "$INSTDIR\.windowlink-update\old-runtime\*.*"
            ClearErrors
            Rename "$INSTDIR\.windowlink-update\old-runtime" "$INSTDIR\.venv"
            IfErrors keep_backup
        ${EndIf}
        ${If} ${FileExists} "$INSTDIR\.windowlink-update\old-source\*.*"
            ClearErrors
            Rename "$INSTDIR\.windowlink-update\old-source" "$INSTDIR\windowlink"
            IfErrors keep_backup
        ${EndIf}
        RMDir /r "$INSTDIR\.windowlink-update"
        MessageBox MB_ICONSTOP "安装未完成。请从托盘退出 WindowLink 及远端窗口后重试。" /SD IDOK
        Goto failed
    keep_backup:
        MessageBox MB_ICONSTOP "安装未完成，旧版本备份保存在 .windowlink-update。" /SD IDOK
    failed:
        SetErrorLevel 2
        Abort
    done:
SectionEnd

Section "Uninstall"
    SetShellVarContext current
    SetOutPath "$INSTDIR"
    ${If} ${FileExists} "$INSTDIR\.venv\*.*"
        ClearErrors
        Rename "$INSTDIR\.venv" "$INSTDIR\.windowlink-removing"
        ${If} ${Errors}
            MessageBox MB_ICONSTOP "请从托盘退出 WindowLink 后再卸载。" /SD IDOK
            SetErrorLevel 2
            Abort
        ${EndIf}
        nsExec::ExecToLog '"$INSTDIR\.windowlink-removing\Scripts\python.exe" -m windowlink.install_desktop --remove-shortcuts'
        Pop $0
        RMDir /r "$INSTDIR\.windowlink-removing"
    ${EndIf}
    RMDir /r "$INSTDIR\windowlink"
    Delete "$INSTDIR\Uninstall.exe"
    ReadRegStr $0 HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WindowLink" "InstallLocation"
    ${If} $0 == $INSTDIR
        DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\WindowLink"
    ${EndIf}
    RMDir "$INSTDIR"
SectionEnd
