# Dolphin, KDE's file manager, used outside Plasma as a dual-pane manager: F3
# splits the window, and KIO opens sftp://, smb://, ftp://, webdav:// and
# nfs:// addresses as ordinary folders. A remote folder dragged into Places
# stays there as a saved connection. sftp://<host> goes through ~/.ssh/config,
# so it uses the same aliases and keys as ssh.
#
# kio-extras holds those protocols. Krusader uses the same KIO, so it gets
# them too. kio-fuse lets apps that aren't KDE's open a remote file Dolphin
# hands them. KWallet keeps the passwords KIO saves (SMB, FTP, WebDAV): its
# kwalletd6 is now a shim over a Secret Service store, and the first save may
# ask to create a wallet.
#
# Dolphin also answers org.freedesktop.FileManager1, so "Show in folder" from
# other apps opens it.
{ pkgs, lib, config, ... }:

let cfg = config.modules.apps.dolphin;
in {
  options.modules.apps.dolphin = {
    enable = lib.mkEnableOption "Dolphin with KIO's network protocols";
  };

  config = lib.mkIf cfg.enable {
    environment.systemPackages = with pkgs.kdePackages; [
      dolphin
      kio-extras
      kio-fuse
      kwallet
    ];
  };
}
