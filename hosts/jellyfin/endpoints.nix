# How Jellyfin is reached: jellyfin.lab118.xyz, in the LAN and over the VPN
# only. AdGuard rewrites the name to this VM. nginx serves it with a Let's
# Encrypt certificate (Porkbun DNS-01, because nothing on the Internet can
# reach this VM) and passes it to Jellyfin on loopback. There's no Pangolin
# resource.
{ config, lib, pkgs, ... }:
let
  facts = import ./facts.nix;
  inherit (facts) domain;

  access = lib.concatMapStrings (s: "allow ${s};\n") facts.allowedSources + "deny all;\n";
in
{
  sops.secrets."porkbun/api-key" = { };
  sops.secrets."porkbun/secret-api-key" = { };

  security.acme = {
    acceptTerms = true;
    defaults.email = "hello@justin-arnold.com";
    certs.${domain} = {
      dnsProvider = "porkbun";
      # Check propagation against public DNS, not the lab's split-horizon view.
      dnsResolver = "1.1.1.1:53";
      credentialFiles = {
        PORKBUN_API_KEY_FILE = config.sops.secrets."porkbun/api-key".path;
        PORKBUN_SECRET_API_KEY_FILE = config.sops.secrets."porkbun/secret-api-key".path;
      };
      environmentFile = pkgs.writeText "porkbun-acme.env" ''
        PORKBUN_PROPAGATION_TIMEOUT=900
        PORKBUN_POLLING_INTERVAL=30
        PORKBUN_TTL=600
      '';
      group = config.services.nginx.group;
    };
  };

  services.nginx = {
    enable = true;
    recommendedProxySettings = true;
    recommendedTlsSettings = true;
    recommendedOptimisation = true;
    recommendedGzipSettings = true;

    # Requests by IP or for unknown names get nothing (no certificate, no content).
    virtualHosts."_" = {
      default = true;
      rejectSSL = true;
      locations."/".return = "444";
    };

    virtualHosts.${domain} = {
      useACMEHost = domain;
      acmeRoot = null;
      forceSSL = true;
      locations."/" = {
        proxyPass = "http://127.0.0.1:${toString facts.jellyfinPort}";
        # Jellyfin's dashboard and players keep a websocket open.
        proxyWebsockets = true;
        extraConfig = access + ''
          # Streams go straight through instead of filling nginx's buffers.
          proxy_buffering off;
          # Subtitles and images uploaded in the dashboard.
          client_max_body_size 20M;
        '';
      };
    };
  };

  assertions = [
    {
      assertion = let v = config.services.nginx.virtualHosts.${domain}; in
        lib.attrNames v.locations == [ "/" ] && lib.hasPrefix access v.locations."/".extraConfig;
      message = "jellyfin: ${domain} has one location, and it starts by allowing only ${toString facts.allowedSources}.";
    }
    {
      assertion = lib.attrNames config.services.nginx.virtualHosts == lib.sort lib.lessThan [ "_" domain ];
      message = "jellyfin: nginx serves ${domain} and refuses everything else.";
    }
  ];
}
