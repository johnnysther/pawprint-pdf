; Builds the setup file. release.py calls it with a folder that has passed the personal information check.
; ISCC /DVersion=<version> "/DSrc=<bundle folder>" "/O<output folder>" installer.iss
#ifndef Name
  #define Name "요랑이 PDF"
  #define Id "{{6D0B7C52-3A0E-4C1B-9B57-9F6E1C2A7D41}"
#endif
#define Exe "요랑이PDF.exe"

[Setup]
AppId={#Id}
AppName={cm:App}
AppVersion={#Version}
AppVerName={cm:App}
AppPublisher=요랑이
AppCopyright=GNU AGPL 3.0
AppMutex=YorangPDF
ShowLanguageDialog=no
VersionInfoProductName={#Name}
VersionInfoDescription={#Name}
VersionInfoVersion={#Version}
DefaultDirName={autopf}\{cm:App}
DisableProgramGroupPage=yes
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=commandline
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputBaseFilename=요랑이PDF_설치
Compression=lzma2/max
SolidCompression=yes
SetupIconFile=docs\installer\setup.ico
UninstallDisplayIcon={app}\{#Exe}
UninstallDisplayName={cm:App}
WizardStyle=modern dynamic
WizardImageFile=docs\installer\side.png
WizardImageFileDynamicDark=docs\installer\side_dark.png
WizardSmallImageFile=docs\installer\small.png
WizardSmallImageFileDynamicDark=docs\installer\small.png

[Languages]
; The first one is used when Windows is in another language
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "ko"; MessagesFile: "compiler:Languages\Korean.isl"
Name: "ja"; MessagesFile: "compiler:Languages\Japanese.isl"

[Messages]
; Replaces the particle pairs and translated wording in the default Korean messages
ko.WizardSelectDir=설치 위치 선택
ko.SelectDirDesc=요랑이 PDF를 설치할 폴더를 선택하세요.
ko.SelectDirLabel3=다음 폴더에 요랑이 PDF를 설치합니다.
ko.SelectDirBrowseLabel=계속하려면 '다음'을 클릭하세요. 다른 폴더에 설치하려면 '찾아보기'를 클릭하세요.
ko.WizardSelectTasks=바로 가기
ko.SelectTasksDesc=바탕 화면에 바로 가기를 만들지 선택하세요.
ko.SelectTasksLabel2=선택을 마치면 '다음'을 클릭하세요.
ko.ReadyLabel1=요랑이 PDF를 설치할 준비가 되었습니다.
ko.ReadyLabel2a='설치'를 클릭하세요. 설정을 바꾸려면 '뒤로'를 클릭하세요.
ko.ReadyLabel2b='설치'를 클릭하세요.
ko.InstallingLabel=요랑이 PDF를 설치하고 있습니다. 잠시 기다리세요.
ko.FinishedHeadingLabel=요랑이 PDF 설치 완료
ko.FinishedLabel=요랑이 PDF를 설치했습니다. 바탕 화면이나 시작 메뉴에서 실행할 수 있습니다.
ko.FinishedLabelNoIcons=요랑이 PDF를 설치했습니다. 시작 메뉴에서 실행할 수 있습니다.
ko.SetupAppRunningError=요랑이 PDF가 실행 중입니다.%n%n열려 있는 요랑이 PDF를 모두 닫은 뒤 '확인'을 클릭하세요. 설치를 그만두려면 '취소'를 클릭하세요.
ko.UninstallAppRunningError=요랑이 PDF가 실행 중입니다.%n%n열려 있는 요랑이 PDF를 모두 닫은 뒤 '확인'을 클릭하세요. 제거를 그만두려면 '취소'를 클릭하세요.
ko.ConfirmUninstall=요랑이 PDF를 제거할까요?
ko.UninstallStatusLabel=요랑이 PDF를 제거하고 있습니다. 잠시 기다리세요.
ko.UninstalledAll=요랑이 PDF를 제거했습니다.
ko.StatusUninstalling=요랑이 PDF를 제거하는 중입니다.

[CustomMessages]
ko.App=요랑이 PDF
en.App=Pawprint PDF
ja.App=Pawprint PDF
ko.Tools=요랑이 PDF 도구
en.Tools=Pawprint PDF Tools
ja.Tools=Pawprint PDFツール
ko.TaskDesktop=바탕 화면에 요랑이 PDF 바로 가기 만들기
en.TaskDesktop=Create a desktop shortcut for Pawprint PDF
ja.TaskDesktop=デスクトップにPawprint PDFのショートカットを作成する
ko.TaskTools=바탕 화면에 요랑이 PDF 도구 바로 가기 만들기 (병합·분할·추출·변환)
en.TaskTools=Create a desktop shortcut for Pawprint PDF Tools (merge, split, extract, convert)
ja.TaskTools=デスクトップにPawprint PDFツールのショートカットを作成する (結合、分割、抽出、変換)
ko.Register=요랑이 PDF를 '연결 프로그램' 목록에 추가하고 있습니다.
en.Register=Adding Pawprint PDF to the Open with list...
ja.Register=「プログラムから開く」にPawprint PDFを追加しています...
ko.MakeDefault=PDF 파일을 요랑이 PDF로 열도록 설정
en.MakeDefault=Open PDF files with Pawprint PDF
ja.MakeDefault=PDFファイルをPawprint PDFで開くように設定する
ko.Launch=요랑이 PDF 실행
en.Launch=Launch Pawprint PDF
ja.Launch=Pawprint PDFを起動する
ko.EraseAsk=이 PC의 '%1' 계정에 저장된 자동 입력 정보와 도장 이미지, 직접 만든 양식도 삭제할까요?
en.EraseAsk=Also delete the settings and stamp images saved for the account '%1' on this PC?
ja.EraseAsk=このPCの「%1」アカウントに保存されている設定と印影の画像も削除しますか？
ko.EraseNote='아니요'를 선택하면 다시 설치한 후 기존 정보를 사용할 수 있습니다. 저장한 PDF 파일은 삭제되지 않습니다.
en.EraseNote=If you choose No, they will be available again after you reinstall. Your PDF files are not deleted.
ja.EraseNote=「いいえ」を選ぶと、再インストール後もそのまま使えます。保存したPDFファイルは削除されません。

[Tasks]
Name: "desktop"; Description: "{cm:TaskDesktop}"
Name: "tools"; Description: "{cm:TaskTools}"

[InstallDelete]
; Removes parts that only older versions had. Other folders may hold files the user added, so those are only overwritten
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#Src}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{cm:App}"; Filename: "{app}\{#Exe}"; WorkingDir: "{app}"
Name: "{autodesktop}\{cm:App}"; Filename: "{app}\{#Exe}"; WorkingDir: "{app}"; Tasks: desktop
Name: "{autoprograms}\{cm:Tools}"; Filename: "{app}\{#Exe}"; Parameters: "--tools"; WorkingDir: "{app}"
Name: "{autodesktop}\{cm:Tools}"; Filename: "{app}\{#Exe}"; Parameters: "--tools"; WorkingDir: "{app}"; Tasks: tools

[Run]
Filename: "{app}\{#Exe}"; Parameters: "--register"; Flags: runasoriginaluser waituntilterminated; StatusMsg: "{cm:Register}"
; The user has to set the default program in Windows Settings, so open that page. Do not ask if it is already the default. Start the program only when chosen, so it does not cover the Settings window
Filename: "{app}\{#Exe}"; Parameters: "--default"; Description: "{cm:MakeDefault}"; Flags: runasoriginaluser nowait postinstall skipifsilent; Check: not IsDefault
Filename: "{app}\{#Exe}"; Description: "{cm:Launch}"; Flags: runasoriginaluser nowait postinstall skipifsilent unchecked; Check: not IsDefault
Filename: "{app}\{#Exe}"; Description: "{cm:Launch}"; Flags: runasoriginaluser nowait postinstall skipifsilent; Check: IsDefault
Filename: "{app}\사용안내.pdf"; Description: "사용 안내 보기"; Languages: ko; Flags: runasoriginaluser shellexec nowait postinstall skipifsilent unchecked

[UninstallRun]
Filename: "{app}\{#Exe}"; Parameters: "--unregister"; Flags: waituntilterminated; RunOnceId: "openwith"

[Code]
function AssocQueryString(Flags: DWORD; Str: Integer; Assoc: String; Extra: Integer; Data: String; var Size: DWORD): Integer;
  external 'AssocQueryStringW@shlwapi.dll stdcall';

function IsDefault: Boolean;
var
  Data: String;
  Size: DWORD;
begin
  Size := 300;
  SetLength(Data, Size);
  Result := (AssocQueryString(0, 20, '.pdf', 0, Data, Size) = 0) and (Copy(Data, 1, Size - 1) = 'YorangPDF.pdf');
  Log('기본 PDF 프로그램: ' + Copy(Data, 1, Size - 1));
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
var
  Data: String;
begin
  if (Step <> usPostUninstall) or UninstallSilent then
    exit;
  Data := ExpandConstant('{localappdata}\YorangPDF');
  if DirExists(Data) then
    if MsgBox(FmtMessage(CustomMessage('EraseAsk'), [GetUserNameString]) + #13#10#13#10 + CustomMessage('EraseNote'),
              mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      DelTree(Data, True, True, True);
end;
