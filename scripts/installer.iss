; 「微兆 傳下去」安裝檔（一般版＋附 small 模型的離線版）
; 由 scripts/build.py --installer 呼叫，傳入：
;   /DSourceDir=<PyInstaller 產出資料夾>  /DOutputDir=<安裝檔輸出資料夾>  /DAppVersion=0.1.0
;   離線版另加 /DOffline /DModelDir=<small 模型資料夾>（安裝到 {app}\models\small，程式優先使用）
;
; 設計：
;   - 只裝在目前使用者、不需系統管理員（開機自動啟動也寫 HKCU，一致）
;   - 安裝時不建立開機自動啟動（預設不開）；解除安裝時移除
;   - 解除安裝刪除安裝資料夾；使用者的設定（%APPDATA%）與紀錄（文件）保留——系統不自動刪資料
;   - AppId 固定，日後升級版靠它辨認同一產品，不可再改
;   - 檔名與內部識別碼由 WaysemVoiceHelper 改為 PassItDown：不沿用舊安裝資料夾（UsePreviousAppDir=no），
;     安裝時刪掉舊資料夾與舊名稱的開機啟動項；舊的設定資料夾與金鑰由程式第一次啟動時搬遷（app/legacy.py）

#ifndef AppVersion
  #define AppVersion "0.1.1"
#endif
#ifndef SourceDir
  #error 需由 scripts/build.py 傳入 /DSourceDir
#endif
#ifndef OutputDir
  #error 需由 scripts/build.py 傳入 /DOutputDir
#endif
#ifdef Offline
  #ifndef ModelDir
    #error 離線版需傳入 /DModelDir
  #endif
  #define Suffix "-offline"
#else
  #define Suffix ""
#endif

[Setup]
AppId={{D7A4E8E4-8E6E-4C0F-BCE3-13AA7C4E5F2C}
AppName=微兆 傳下去
AppVersion={#AppVersion}
AppVerName=微兆 傳下去 {#AppVersion}
AppPublisher=微兆 Waysem
DefaultDirName={localappdata}\Programs\PassItDown
UsePreviousAppDir=no
DefaultGroupName=微兆 傳下去
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir={#OutputDir}
OutputBaseFilename=PassItDown-{#AppVersion}{#Suffix}-setup
SetupIconFile=..\app\ui\assets\icon.ico
UninstallDisplayIcon={app}\PassItDown.exe
UninstallDisplayName=微兆 傳下去
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
AppMutex=Waysem.PassItDown,Waysem.VoiceHelper
CloseApplications=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0

[Languages]
Name: "zh_tw"; MessagesFile: "inno\ChineseTraditional.isl"

[Tasks]
; 桌面捷徑預設勾選：現場使用者多半從桌面開程式
Name: "desktopicon"; Description: "建立桌面捷徑"; GroupDescription: "其他："

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
#ifdef Offline
Source: "{#ModelDir}\*"; DestDir: "{app}\models\small"; Flags: ignoreversion recursesubdirs
#endif

[InstallDelete]
; 舊名稱的安裝資料夾（WaysemVoiceHelper）：同一個 AppId 升級時不留下孤兒檔案
Type: filesandordirs; Name: "{localappdata}\Programs\WaysemVoiceHelper"

[Icons]
Name: "{autoprograms}\微兆 傳下去"; Filename: "{app}\PassItDown.exe"
Name: "{autodesktop}\傳下去"; Filename: "{app}\PassItDown.exe"; Tasks: desktopicon

[Registry]
; ValueType: none＝安裝時不建立；uninsdeletevalue＝解除安裝時刪掉使用者事後勾選產生的開機自動啟動
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "WaysemPassItDown"; Flags: dontcreatekey uninsdeletevalue
; 舊名稱的開機啟動項指向已刪除的舊 exe：安裝時就刪（deletevalue），程式啟動時再依設定檔重寫新名稱
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "WaysemVoiceHelper"; Flags: dontcreatekey deletevalue uninsdeletevalue

[Run]
Filename: "{app}\PassItDown.exe"; Description: "立即啟動「傳下去」"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}"

[Code]
// 解除安裝時詢問是否一併刪除設定與金鑰。預設「否」；錄音紀錄不刪；靜默解除不問也不刪。
// usUninstall 時程式檔還在，交給主程式 --purge-user-data 刪（金鑰在 Windows 認證管理員，用主程式同一套 keyring 刪最穩）。
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ResultCode: Integer;
begin
  if (CurUninstallStep = usUninstall) and (not UninstallSilent) then
    if MsgBox('要一併刪除「傳下去」的設定與金鑰嗎？' + #13#10#13#10 +
              '會刪除：設定、自訂模板與 logo、記錄檔，以及存在 Windows 認證管理員的整理／轉錄服務金鑰。' + #13#10 +
              '不會刪除：錄音紀錄資料夾（預設在「文件\傳下去」）。' + #13#10#13#10 +
              '電腦要交給別人使用時，建議選「是」。',
              mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      if (not Exec(ExpandConstant('{app}\PassItDown.exe'), '--purge-user-data', '', SW_HIDE,
                   ewWaitUntilTerminated, ResultCode)) or (ResultCode <> 0) then
        MsgBox('部分設定或金鑰沒有刪除，請參考安裝說明「解除安裝」一節手動刪除。', mbError, MB_OK);
end;
