// Uninstall lifecycle for the full installer.
// Registry entries owned by [Registry] are removed by the scoped uninstall log.

procedure DeleteInstallerRegistryParentIfEmpty();
begin
  // This vendor key can also contain profile settings from installed versions.
  if IsAdminInstallMode() then
    RegDeleteKeyIfEmpty(HKLM64, 'Software\Solin')
  else
    RegDeleteKeyIfEmpty(HKCU64, 'Software\Solin');
end;

procedure DeleteCameraStorage();
begin
  // DelTree does not follow reparse points. Never schedule deletion by path:
  // reinstalling the same immutable version before reboot must remain safe.
  if not DelTree(CameraStorageRoot(), True, True, True) then
    Log('Deferred loaded virtual-camera files for cleanup by a later install.');
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  AppDir: String;
  CameraFilterX64Path: String;
  CameraFilterX86Path: String;
begin
  AppDir := ExpandConstant('{app}');

  case CurUninstallStep of

    usAppMutexCheck:
    begin
      if not ConfirmCloseRunningSolin() then Abort();
    end;

    usUninstall:
    begin
      // Unregister both DirectShow registry views before deleting the immutable
      // pair. When no registration remains, there is no DLL to unregister.
      CameraFilterX64Path := '';
      RegQueryStringValue(
        CameraRegistrationRootKey(True), CameraClassKey(), '', CameraFilterX64Path
      );
      if FileExists(CameraFilterX64Path) and
         not RunCameraRegsvr(CameraFilterX64Path, True, True, True) then
        Log('x64 virtual-camera cleanup failed during uninstall.');
      RemoveCameraRegistrationView(CameraRegistrationRootKey(True));

      CameraFilterX86Path := '';
      RegQueryStringValue(
        CameraRegistrationRootKey(False), CameraClassKey(), '', CameraFilterX86Path
      );
      if FileExists(CameraFilterX86Path) and
         not RunCameraRegsvr(CameraFilterX86Path, False, True, True) then
        Log('x86 virtual-camera cleanup failed during uninstall.');
      RemoveCameraRegistrationView(CameraRegistrationRootKey(False));
    end;

    usPostUninstall:
    begin
      DeleteCameraStorage();
      DeleteInstallerRegistryParentIfEmpty();
      // Remove the install directory itself ONLY if it is now empty
      RemoveDir(AppDir);
    end;

  end;
end;
