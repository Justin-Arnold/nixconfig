# How the music host is reached from home: music.lab118.xyz (Navidrome) and
# explo.lab118.xyz (Explo's web UI), in the LAN and over the VPN only.
# AdGuard rewrites both names to this VM. nginx serves them with one Let's
# Encrypt certificate (Porkbun DNS-01, because nothing on the Internet can
# reach this VM).
#
# From outside, Navidrome is music.servicestack.xyz through Pangolin, whose
# Newt goes straight to port 4533 (./configuration.nix), not through nginx.
# nginx turns the Newt away, so Explo's web UI never reaches Pangolin.
{ config, lib, pkgs, ... }:
let
  facts = import ./facts.nix;
  inherit (facts) domain exploDomain;

  allow = sources: lib.concatMapStrings (s: "allow ${s};\n") sources + "deny all;\n";
  notViaPangolin = "deny ${facts.pangolinNewt};\n";
  access = notViaPangolin + allow facts.allowedSources;

  site = port: {
    useACMEHost = domain;
    acmeRoot = null;
    forceSSL = true;
    locations."/" = {
      proxyPass = "http://127.0.0.1:${toString port}";
      proxyWebsockets = true;
      extraConfig = access;
    };
  };
in
{
  sops.secrets."porkbun/api-key" = { };
  sops.secrets."porkbun/secret-api-key" = { };

  security.acme = {
    acceptTerms = true;
    defaults.email = "hello@justin-arnold.com";
    certs.${domain} = {
      extraDomainNames = [ exploDomain ];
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

    virtualHosts.${domain} = site facts.navidromePort;
    virtualHosts.${exploDomain} = site facts.exploPort;
  };

  assertions = [
    {
      assertion = lib.all
        (name: let v = config.services.nginx.virtualHosts.${name}; in
          lib.attrNames v.locations == [ "/" ] && lib.hasPrefix access v.locations."/".extraConfig)
        [ domain exploDomain ];
      message = "music: ${domain} and ${exploDomain} each have one location, and it starts by denying Pangolin's Newt (${facts.pangolinNewt}) and then allows only ${toString facts.allowedSources}.";
    }
    {
      assertion = lib.attrNames config.services.nginx.virtualHosts == lib.sort lib.lessThan [ "_" domain exploDomain ];
      message = "music: nginx serves ${domain} and ${exploDomain} and refuses everything else.";
    }
  ];
}
