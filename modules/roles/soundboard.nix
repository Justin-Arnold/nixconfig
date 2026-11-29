# modules/roles/soundboard.nix
#
# A soundboard for game and voice chat: clips go out on the same input as
# your voice.
#
# PipeWire gets two devices:
#   Soundboard        an output. Anything played into it comes back out of
#                     "Mic + Soundboard".
#   Mic + Soundboard  an input: roles.soundboard.mic with the Soundboard
#                     mixed in. Pick it as the microphone in the game.
#
# `soundboard play F1` plays the clip on F1 into the Soundboard and to the
# speakers, so you hear what the others hear; a new clip cuts off the one
# playing. `soundboard stop` stops it. A clip is any audio file in
# ~/Music/Soundboard whose name starts with its key: "F1.mp3",
# "F1 - my mind is telling me no.mp3". Super + F1 … F9 play them and
# Super + F10 stops them (home/dotfiles/hyprland/config/soundboard.lua).
{ config, lib, pkgs, ... }:
let
  cfg = config.roles.soundboard;

  soundboard = pkgs.writeShellApplication {
    name = "soundboard";
    runtimeInputs = [ pkgs.pipewire pkgs.libnotify pkgs.procps pkgs.coreutils ];
    text = ''
      clips="''${SOUNDBOARD_DIR:-$HOME/Music/Soundboard}"

      usage() {
        echo "usage: soundboard {play <key>|stop}" >&2
      }

      # The players are started as "soundboard-clip" so they can be found
      # again; pw-cat then needs --playback, as it picks its mode from its name.
      stop() {
        pkill -u "$(id -u)" -f '^soundboard-clip ' || true
      }

      case "''${1:-}" in
        play)
          key="''${2:-}"
          if [ -z "$key" ]; then
            usage
            exit 64
          fi
          mkdir -p "$clips"
          shopt -s nullglob
          found=("$clips/$key".* "$clips/$key "* "$clips/$key-"* "$clips/$key"_*)
          if [ ''${#found[@]} -eq 0 ]; then
            notify-send -a Soundboard "No clip on $key" \
              "Add one to $clips with a name that starts with $key, like \"$key - name.mp3\"."
            exit 1
          fi
          stop
          (exec -a soundboard-clip pw-cat --playback --target soundboard "''${found[0]}") &
          (exec -a soundboard-clip pw-cat --playback "''${found[0]}") &
          wait
          ;;
        stop)
          stop
          ;;
        *)
          usage
          exit 64
          ;;
      esac
    '';
  };
in
{
  options.roles.soundboard = {
    enable = lib.mkEnableOption "the soundboard and its Mic + Soundboard input";

    mic = lib.mkOption {
      type = lib.types.str;
      example = "alsa_input.usb-Focusrite_Scarlett_Solo_4th_Gen-00.HiFi__Mic1__source";
      description = ''
        node.name of the microphone to mix with the clips, as
        `pw-cli ls Node` or `wpctl inspect` prints it. It is named rather than
        taken from the default input so that choosing "Mic + Soundboard" as
        the default can't feed it back into itself.
      '';
    };
  };

  config = lib.mkIf cfg.enable {
    environment.systemPackages = [ soundboard ];

    services.pipewire.extraConfig.pipewire."90-soundboard" = {
      "context.modules" = [
        # The Soundboard output, and the Mic + Soundboard input it comes back
        # out of. A loopback's capture end is what gets played into, its
        # playback end what gets recorded from.
        {
          name = "libpipewire-module-loopback";
          args = {
            "node.description" = "Soundboard";
            "audio.position" = [ "FL" "FR" ];
            "capture.props" = {
              "node.name" = "soundboard";
              "node.description" = "Soundboard";
              "media.class" = "Audio/Sink";
              # Never picked as the default output or input.
              "priority.session" = 0;
            };
            "playback.props" = {
              "node.name" = "soundboard-mic";
              "node.description" = "Mic + Soundboard";
              "media.class" = "Audio/Source";
              "priority.session" = 0;
            };
          };
        }
        # The mic, played into the Soundboard. Without the mic it waits for
        # it rather than fall back to the default input.
        {
          name = "libpipewire-module-loopback";
          args = {
            "node.description" = "Mic into the Soundboard";
            "audio.position" = [ "MONO" ];
            "capture.props" = {
              "node.name" = "soundboard.mic-capture";
              "target.object" = cfg.mic;
              "node.dont-fallback" = true;
              "node.linger" = true;
            };
            "playback.props" = {
              "node.name" = "soundboard.mic-playback";
              "target.object" = "soundboard";
              "node.dont-fallback" = true;
              "node.linger" = true;
            };
          };
        }
      ];
    };
  };
}
