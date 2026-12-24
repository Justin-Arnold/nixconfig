# theming

The desktop apps share one color theme, chosen by `systemProfile.theme` in
`modules/common/systemProfile.nix`. It is `"gneiss"` by default, a theme
that began here (below); `"zenwritten-dark"` and `"nord"` are the other
choices. Each app maps it to that app's own port of the theme, so switching
is one line and a rebuild. Fonts are separate: `systemProfile.fonts.primary`.

Zenwritten is the zero-saturation variant of
[Zenbones](https://github.com/zenbones-theme/zenbones.nvim). Where an app
already has a port of Zenwritten or Nord, it's used as is and pinned by
`flake.lock`, and its app-specific colors stay with that port.

## Gneiss

Gneiss (pronounced "nice") is Nord's colors on neutral dark grays. It
began in this repo and is now a project of its own,
[gneiss-theme/gneiss](https://github.com/gneiss-theme/gneiss), which holds
its palette, its ports and their docs. nixconfig takes it as the `gneiss`
flake input, with nixpkgs following nixconfig's:

- `inputs.gneiss.lib.palette.colors`: its roles, one of the palettes below.
- `inputs.gneiss.lib.wayle.palette`: its Wayle theme's colors, as Wayle's
  config spells them.
- `inputs.gneiss.packages.<system>`: its ports, `neovim`, `vscode`,
  `alacritty`, `vicinae`, `wayle` and `obsidian`.

To change a Gneiss color or port, change it there, then run
`nix flake update gneiss` here.

## Switching

Set it on a host, or change the default for all of them:

```nix
systemProfile.theme = "nord";
```

Then rebuild. Apps that are already open pick it up when restarted.

## Where each app's theme comes from

| App | Zenwritten Dark | Nord | Gneiss | Module | Hosts |
|---|---|---|---|---|---|
| Vicinae | built in (`zenwritten-dark`) | built in (`nord`) | the gneiss input's `vicinae`, installed as `gneiss` | `home/apps/hyprland.nix` | Hyprland desktops |
| Alacritty | Zenbones' own export, `extras/alacritty/zenwritten_dark.toml` in `pkgs.vimPlugins.zenbones-nvim` | `nord` from `pkgs.alacritty-theme` | the gneiss input's `alacritty` | `home/apps/alacritty.nix` | GUI hosts, incl. Macs |
| VS Code | `rpbritton.zenbones` from the Marketplace (not in nixpkgs), theme `Zenbones Zenwritten Dark` | `arcticicestudio.nord-visual-studio-code`, theme `Nord` | the gneiss input's `vscode`, theme `Gneiss` | `home/apps/vscode.nix` | GUI hosts, incl. Macs |
| Neovim | `pkgs.vimPlugins.zenbones-nvim` with `lush-nvim`, colorscheme `zenwritten` | `pkgs.vimPlugins.gbprod-nord`, colorscheme `nord` | the gneiss input's `neovim`, colorscheme `gneiss` | `home/apps/neovim.nix` | every host |
| Wayle | the palette, plus a `zenwritten-dark` theme file so it's listed in Wayle's settings | the palette (Wayle's own Nord values) | the gneiss input's `wayle` theme file, and its colors (`lib.wayle.palette`) in the config | `home/apps/wayle.nix` | Hyprland desktops |
| Hyprland borders | the palette: `accent` for the focused window, `border` for the rest | the palette | the palette | `home/apps/hyprland.nix`, `home/dotfiles/hyprland/init.lua` | Hyprland desktops |
| hy3 tab bars | the palette: `accent` for the focused tab, grays for the others, `red` urgent, `yellow` locked | the palette | the palette | `home/dotfiles/hyprland/config/layout.lua` | Hyprland desktops |
| hyprshell switcher | the palette, as its CSS variables | the palette | the palette | `home/apps/hyprshell.nix` | NixOS GUI hosts |
| lazygit | the palette, as `gui.theme`; diffs use the terminal's colors | the palette | the palette | `home/apps/lazygit.nix` | every host |
| Mailspring | the palette, in a theme built on Mailspring's Dark, `ui-system-profile` | the palette | the palette | `home/apps/mailspring/` | NixOS GUI hosts |
| GTK 3 and 4, and Electron's native menus | the palette, as libadwaita's color names, over the `adw-gtk3-dark` theme | the palette | the palette | `home/apps/gtk.nix` | NixOS GUI hosts |

All three VS Code extensions stay installed, so any of them can be previewed
from the theme picker. The choice doesn't persist: settings.json is a Home
Manager link.

The VS Code extension is pinned by version and hash. To update it, change
`version`, set `hash = lib.fakeHash`, rebuild, and copy the hash from the
error.

Zen Browser isn't covered yet. It keeps the Nord theme add-on that was
installed by hand.

## The palette

Apps with no port of the theme, or none that can be picked by name from
their config, are themed from raw colors: `systemProfile.palette`, the
`[colors]` table of `modules/common/themes/<theme>.toml`, or Gneiss's
roles from its input. Each gives every color a role, such as `bg`,
`surface`, `fg-muted`, `accent` or `red`; the TOML files here say where each
comes from and what it's for. Every value in `zenwritten-dark.toml` is
Zenbones' own.

Every palette must have Gneiss's roles; evaluation fails if one doesn't.
Adding a theme means adding a palette with those roles, which also adds it
to `systemProfile.theme`, and mapping it in each app above that uses a port.

- Wayle, for Zenwritten Dark and Nord, takes ten of the roles as
  `styling.palette` (`primary` is `accent`); Gneiss has its own Wayle
  theme. Its config spells one `fg-muted` and its theme files
  `fg_muted`; Wayle's config schema doesn't catch the wrong one, it just
  falls back to Wayle's default color.
- Hyprland reads all of them from `hypr/hyprland/data/colors.lua`,
  generated by `home/apps/hyprland.nix`, as hex without the `#`. The
  window borders and hy3's tab bars use it.
- hyprshell and lazygit take them straight from `systemProfile.palette`.
- GTK takes them as libadwaita's color names: `@define-color` in
  `gtk-3.0/gtk.css`, which the `adw-gtk3-dark` theme reads, and CSS
  variables in `gtk-4.0/gtk.css`, which libadwaita reads. Cards and shades
  keep libadwaita's see-through defaults. Electron apps on Linux draw their
  native menus, such as Mailspring's right-click menu, from GTK 3's menu
  colors, so those follow the palette too and not the app's own theme.
  GTK 2 keeps Adwaita-dark, since adw-gtk3 has no GTK 2 theme.
- Mailspring's theme is `home/apps/mailspring/theme/ui-variables.less`,
  with each role in double braces filled in from the palette, as in
  Gneiss's own templates. It imports Mailspring's Dark theme and recolors
  it, and draws the unread dot and important tag in the palette's colors.
  The `mailspring-theme` check compiles it and all of Mailspring's
  stylesheets through Mailspring's own less-cache, since a theme that
  doesn't compile isn't used. It also checks that each one comes out the
  same as with the theme flattened, Dark's file followed by its colors. For
  now it lives here, not in the gneiss repo.

## Settings saved by the apps

Some apps save a theme picked in their own settings, which could otherwise
win over the one set here.

| App | Where it saves | What happens |
|---|---|---|
| Vicinae | `~/.config/vicinae/settings.json` | The theme set here is loaded through `VICINAE_OVERRIDES` and wins over it on the next start. A theme picked in Vicinae lasts until then. |
| Wayle | `~/.config/wayle/runtime.toml` | Runtime settings take precedence until the next config change, which resets overrides for settings declared in Home Manager. Use `wayle config reset styling.palette.<role>` to reset one color sooner. The bar uses the accent for the active workspace and next call, with warning and error colors for low and critical battery. |
| Mailspring | `~/.config/Mailspring/config.json`, with the accounts | Nothing here writes that file, so pick the theme once in Preferences > Appearance, by the theme's name ("Gneiss"). Its package name, `ui-system-profile`, is the same for every theme, so it stays picked when `systemProfile.theme` changes. |
| VS Code | nowhere | settings.json is read-only. |
| Neovim, Alacritty, Hyprland, hyprshell, lazygit | nowhere | |
