; Included by electron-builder's NSIS script (electron-builder.yml: nsis.include).

; "Open with > Kotoba" in Explorer (src/openfiles.js reads the path). Only
; listed there (OpenWithProgids), never made the default app -- which is what
; electron-builder's own fileAssociations would do: it overwrites the
; extension's default value. SHELL_CONTEXT is the user's registry here
; (perMachine: false). Keep the list in step with openfiles.js's EXTENSIONS.
!macro kotobaRefreshExplorer
  ; SHCNE_ASSOCCHANGED: Explorer rereads the associations now.
  System::Call 'shell32::SHChangeNotify(i 0x08000000, i 0, p 0, p 0)'
!macroend

!macro customInstall
  WriteRegStr SHELL_CONTEXT "Software\Classes\Kotoba.Book" "" "Book"
  WriteRegStr SHELL_CONTEXT "Software\Classes\Kotoba.Book\DefaultIcon" "" "$INSTDIR\${APP_EXECUTABLE_FILENAME},0"
  WriteRegStr SHELL_CONTEXT "Software\Classes\Kotoba.Book\Application" "ApplicationName" "Kotoba"
  WriteRegStr SHELL_CONTEXT "Software\Classes\Kotoba.Book\shell\open\command" "" '"$INSTDIR\${APP_EXECUTABLE_FILENAME}" "%1"'
  WriteRegStr SHELL_CONTEXT "Software\Classes\.pdf\OpenWithProgids" "Kotoba.Book" ""
  WriteRegStr SHELL_CONTEXT "Software\Classes\.epub\OpenWithProgids" "Kotoba.Book" ""
  WriteRegStr SHELL_CONTEXT "Software\Classes\.mobi\OpenWithProgids" "Kotoba.Book" ""
  WriteRegStr SHELL_CONTEXT "Software\Classes\.docx\OpenWithProgids" "Kotoba.Book" ""
  WriteRegStr SHELL_CONTEXT "Software\Classes\.txt\OpenWithProgids" "Kotoba.Book" ""
  WriteRegStr SHELL_CONTEXT "Software\Classes\.md\OpenWithProgids" "Kotoba.Book" ""
  WriteRegStr SHELL_CONTEXT "Software\Classes\.markdown\OpenWithProgids" "Kotoba.Book" ""
  !insertmacro kotobaRefreshExplorer
!macroend

; Uninstall (not the silent uninstall an upgrade runs first: ${isUpdated}):
; ask whether to delete Kotoba's data too -- the library, downloaded models
; and the Python runtime in %LOCALAPPDATA%\Kotoba (several GB), and the
; window settings and phone pairings in %APPDATA%\Kotoba. The default, and
; the answer for a silent uninstall (/S), is to keep them, as on Linux.
!macro customUnInstall
  DeleteRegKey SHELL_CONTEXT "Software\Classes\Kotoba.Book"
  DeleteRegValue SHELL_CONTEXT "Software\Classes\.pdf\OpenWithProgids" "Kotoba.Book"
  DeleteRegValue SHELL_CONTEXT "Software\Classes\.epub\OpenWithProgids" "Kotoba.Book"
  DeleteRegValue SHELL_CONTEXT "Software\Classes\.mobi\OpenWithProgids" "Kotoba.Book"
  DeleteRegValue SHELL_CONTEXT "Software\Classes\.docx\OpenWithProgids" "Kotoba.Book"
  DeleteRegValue SHELL_CONTEXT "Software\Classes\.txt\OpenWithProgids" "Kotoba.Book"
  DeleteRegValue SHELL_CONTEXT "Software\Classes\.md\OpenWithProgids" "Kotoba.Book"
  DeleteRegValue SHELL_CONTEXT "Software\Classes\.markdown\OpenWithProgids" "Kotoba.Book"
  !insertmacro kotobaRefreshExplorer
  ${ifNot} ${isUpdated}
    MessageBox MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON2 \
      "Also delete your Kotoba library, downloaded voices and models, and Kotoba's runtime?$\r$\n$\r$\nThey are in $LOCALAPPDATA\Kotoba and take several GB. Choose No to keep them for a later reinstall." \
      /SD IDNO IDNO kotoba_keep_data
    RMDir /r "$LOCALAPPDATA\Kotoba"
    RMDir /r "$APPDATA\Kotoba"
    kotoba_keep_data:
  ${endIf}
!macroend
