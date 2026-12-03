; Included by electron-builder's NSIS script (electron-builder.yml: nsis.include).
;
; Uninstall (not the silent uninstall an upgrade runs first: ${isUpdated}):
; ask whether to delete Kotoba's data too -- the library, downloaded models
; and the Python runtime in %LOCALAPPDATA%\Kotoba (several GB), and the
; window settings and phone pairings in %APPDATA%\Kotoba. The default, and
; the answer for a silent uninstall (/S), is to keep them, as on Linux.
!macro customUnInstall
  ${ifNot} ${isUpdated}
    MessageBox MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON2 \
      "Also delete your Kotoba library, downloaded voices and models, and Kotoba's runtime?$\r$\n$\r$\nThey are in $LOCALAPPDATA\Kotoba and take several GB. Choose No to keep them for a later reinstall." \
      /SD IDNO IDNO kotoba_keep_data
    RMDir /r "$LOCALAPPDATA\Kotoba"
    RMDir /r "$APPDATA\Kotoba"
    kotoba_keep_data:
  ${endIf}
!macroend
