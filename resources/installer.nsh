; Keep the established ProgID for users with an existing Windows UserChoice.
; The builder's generated macros overwrite every default and leave orphaned
; extension keys when uninstalling. These hooks use its normal association
; lifecycle, including the post-removal hook after a successful upgrade.
!define SRPROJECT_CLASS "Stingray project"
!define SRPROJECT_EXTENSION "Software\Classes\.srproj"
!define SRPROJECT_CLASS_KEY "Software\Classes\${SRPROJECT_CLASS}"
!define SRPROJECT_COMMAND "$\"$INSTDIR\${PRODUCT_FILENAME}.exe$\" $\"%1$\""
!define SRPROJECT_ICON "$INSTDIR\${PRODUCT_FILENAME}.exe,0"
!define SRPROJECT_OPEN "Open with ${PRODUCT_NAME}"

!macro SRProjectRegisterOwned
  ; Never replace another application's registration, even in the other
  ; registry scope. An old Stingray uninstall may leave only its extension.
  ClearErrors
  EnumRegValue $0 HKCR "${SRPROJECT_CLASS}" 0
  ${If} ${Errors}
    ClearErrors
    EnumRegKey $0 HKCR "${SRPROJECT_CLASS}" 0
    ${If} ${Errors}
      WriteRegStr SHELL_CONTEXT "${SRPROJECT_CLASS_KEY}" "" ""
      WriteRegStr SHELL_CONTEXT "${SRPROJECT_CLASS_KEY}\DefaultIcon" "" "${SRPROJECT_ICON}"
      WriteRegStr SHELL_CONTEXT "${SRPROJECT_CLASS_KEY}\shell" "" "open"
      WriteRegStr SHELL_CONTEXT "${SRPROJECT_CLASS_KEY}\shell\open" "" "${SRPROJECT_OPEN}"
      WriteRegStr SHELL_CONTEXT "${SRPROJECT_CLASS_KEY}\shell\open\command" "" "${SRPROJECT_COMMAND}"
      WriteRegNone SHELL_CONTEXT "${SRPROJECT_EXTENSION}\OpenWithProgids" "${SRPROJECT_CLASS}"
      WriteRegDWORD SHELL_CONTEXT "${INSTALL_REGISTRY_KEY}" SrprojRegistrationOwned 1

      ; Leave existing defaults, including another registry scope, untouched.
      ; A previously installed Stingray version may have left its own stale
      ; default in the current scope; reclaim that known orphan on upgrade.
      ClearErrors
      ReadRegStr $0 HKCR ".srproj" ""
      ${If} ${Errors}
        ; A non-string default can also make ReadRegStr fail. Enumerate the
        ; values so only a genuinely absent unnamed value can be claimed.
        StrCpy $1 0
        ${Do}
          ClearErrors
          EnumRegValue $0 HKCR ".srproj" $1
          ${If} ${Errors}
            WriteRegStr SHELL_CONTEXT "${SRPROJECT_EXTENSION}" "" "${SRPROJECT_CLASS}"
            WriteRegDWORD SHELL_CONTEXT "${INSTALL_REGISTRY_KEY}" SrprojDefaultOwned 1
            ${ExitDo}
          ${EndIf}
          ${If} $0 == ""
            ${ExitDo}
          ${EndIf}
          IntOp $1 $1 + 1
        ${Loop}
      ${ElseIf} $0 == "${SRPROJECT_CLASS}"
        ClearErrors
        ReadRegStr $1 SHELL_CONTEXT "${SRPROJECT_EXTENSION}" ""
        ${IfNot} ${Errors}
        ${AndIf} $1 == "${SRPROJECT_CLASS}"
          WriteRegDWORD SHELL_CONTEXT "${INSTALL_REGISTRY_KEY}" SrprojDefaultOwned 1
        ${EndIf}
      ${EndIf}
      System::Call 'shell32::SHChangeNotify(i,i,i,i) (0x08000000,0x1000,0,0)'
    ${EndIf}
  ${EndIf}
!macroend

; A raw HKCR default is insufficient on Windows when Explorer has retained
; OpenWith history. Restoring our former ProgID can reactivate that history
; and override a working foreign handler. Query the effective association
; before creating any class or OpenWith value. ASSOCSTR_PROGID is 20.
; ASSOCF_NOTRUNCATE, NOFIXUPS, and INIT_IGNOREUNKNOWN prevent truncation,
; implicit registry changes, and treating the generic Unknown fallback as
; a registered handler. A missing association reports 0x80070483.
!macro registerFileAssociations
  StrCpy $2 0
  System::Call 'shlwapi::AssocQueryStringW(i 0x520, i 20, w ".srproj", w "open", w.r0, *i ${NSIS_MAX_STRLEN}) i.r1'
  ${If} $1 = 0
    ${If} $0 == "${SRPROJECT_CLASS}"
      StrCpy $2 1
    ${EndIf}
  ${ElseIf} $1 = -2147023741
    ; An explicitly registered non-Stingray fallback is still user-owned even
    ; if Windows reports no effective handler. Only claim an absent default
    ; or the old dangling Stingray default after its previous uninstall.
    ClearErrors
    ReadRegStr $0 HKCR ".srproj" ""
    ${If} ${Errors}
      ; ReadRegStr can also fail on a non-string value. Fail conservatively
      ; if any value is present when the effective query reports no handler.
      ClearErrors
      EnumRegValue $0 HKCR ".srproj" 0
      ${If} ${Errors}
        StrCpy $2 1
      ${EndIf}
    ${ElseIf} $0 == "${SRPROJECT_CLASS}"
      StrCpy $2 1
    ${EndIf}
    ClearErrors
    ReadRegStr $0 HKCU "Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.srproj\UserChoice" "ProgId"
    ${IfNot} ${Errors}
    ${AndIf} $0 != "${SRPROJECT_CLASS}"
      StrCpy $2 0
    ${EndIf}
  ${EndIf}
  ${If} $2 == 1
    !insertmacro SRProjectRegisterOwned
  ${EndIf}
!macroend

; Older NSIS versions check only for subkeys with /ifempty. Explicitly
; protect any remaining values, including the unnamed default.
!macro SRProjectDeleteEmptyKey KEY
  ClearErrors
  EnumRegValue $0 SHELL_CONTEXT "${KEY}" 0
  ${If} ${Errors}
    DeleteRegKey /ifempty SHELL_CONTEXT "${KEY}"
  ${EndIf}
!macroend

; Delete an individual string only if it still contains the value we installed.
!macro SRProjectDeleteOwnedString KEY VALUE
  ClearErrors
  ReadRegStr $0 SHELL_CONTEXT "${KEY}" ""
  ${IfNot} ${Errors}
  ${AndIf} $0 == "${VALUE}"
    DeleteRegValue SHELL_CONTEXT "${KEY}" ""
  ${EndIf}
  !insertmacro SRProjectDeleteEmptyKey "${KEY}"
!macroend

!macro unregisterFileAssociations
  ReadRegDWORD $0 SHELL_CONTEXT "${INSTALL_REGISTRY_KEY}" SrprojRegistrationOwned
  ${If} $0 == 1
    ReadRegStr $0 SHELL_CONTEXT "${SRPROJECT_CLASS_KEY}\shell\open\command" ""
    ${If} $0 == "${SRPROJECT_COMMAND}"
      ReadRegDWORD $0 SHELL_CONTEXT "${INSTALL_REGISTRY_KEY}" SrprojDefaultOwned
      ${If} $0 == 1
        !insertmacro SRProjectDeleteOwnedString "${SRPROJECT_EXTENSION}" "${SRPROJECT_CLASS}"
      ${EndIf}
      DeleteRegValue SHELL_CONTEXT "${SRPROJECT_EXTENSION}\OpenWithProgids" "${SRPROJECT_CLASS}"
      !insertmacro SRProjectDeleteEmptyKey "${SRPROJECT_EXTENSION}\OpenWithProgids"
      !insertmacro SRProjectDeleteEmptyKey "${SRPROJECT_EXTENSION}"
      !insertmacro SRProjectDeleteOwnedString "${SRPROJECT_CLASS_KEY}\shell\open\command" "${SRPROJECT_COMMAND}"
      !insertmacro SRProjectDeleteOwnedString "${SRPROJECT_CLASS_KEY}\shell\open" "${SRPROJECT_OPEN}"
      !insertmacro SRProjectDeleteOwnedString "${SRPROJECT_CLASS_KEY}\shell" "open"
      !insertmacro SRProjectDeleteOwnedString "${SRPROJECT_CLASS_KEY}\DefaultIcon" "${SRPROJECT_ICON}"
      !insertmacro SRProjectDeleteOwnedString "${SRPROJECT_CLASS_KEY}" ""
      System::Call 'shell32::SHChangeNotify(i,i,i,i) (0x08000000,0x1000,0,0)'
    ${EndIf}
  ${EndIf}
!macroend
