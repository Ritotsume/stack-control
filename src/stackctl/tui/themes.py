"""Temas próprios da TUI.

Orbita: a paleta do colorscheme orbita.nvim (github.com/Ritotsume/orbita.nvim),
fundo grafite quase preto com destaques estilo HUD. Os valores vêm de
`M.palette` em lua/orbita/init.lua.
"""

from __future__ import annotations

from textual.theme import Theme

# Paleta do orbita.nvim
_P = {
    "bg_deep": "#08090b",
    "bg": "#0c0d10",
    "bg_float": "#111318",
    "bg_hl": "#16181d",
    "bg_sel": "#1d2733",
    "bg_hud": "#12303b",
    "border": "#23272f",
    "border_hud": "#1d3540",
    "fg": "#d6dae2",
    "fg_dim": "#9aa1ad",
    "comment": "#666e7c",
    "cyan": "#38d6ff",
    "violet": "#a78bfa",
    "teal": "#2ee6c5",
    "mint": "#86e5a8",
    "magenta": "#f472d0",
    "amber_hi": "#e6bc4f",
    "red": "#ff4f6d",
}

ORBITA = Theme(
    name="orbita",
    primary=_P["cyan"],  # foco e elementos de HUD
    secondary=_P["violet"],
    accent=_P["teal"],
    success=_P["mint"],
    warning=_P["amber_hi"],
    error=_P["red"],
    foreground=_P["fg"],
    background=_P["bg"],
    surface=_P["bg_float"],  # diálogos e menus, como as janelas flutuantes do nvim
    panel=_P["bg_hl"],
    dark=True,
    variables={
        # Linha selecionada em ciano escuro, como o item de menu do nvim (bg_hud).
        "block-cursor-background": _P["bg_hud"],
        "block-cursor-foreground": _P["fg"],
        "block-cursor-text-style": "bold",
        "block-cursor-blurred-background": _P["bg_sel"],
        "block-hover-background": _P["bg_hl"],
        "border": _P["cyan"],
        "border-blurred": _P["border_hud"],
        "footer-background": _P["bg_deep"],
        "footer-key-foreground": _P["cyan"],
        "footer-description-foreground": _P["fg_dim"],
        "input-selection-background": f"{_P['bg_sel']} 90%",
        "input-cursor-background": _P["cyan"],
        "input-cursor-foreground": _P["bg"],
        "button-color-foreground": _P["bg"],
        "foreground-muted": _P["comment"],
        "scrollbar": _P["border_hud"],
        "scrollbar-hover": _P["bg_hud"],
        "scrollbar-active": _P["cyan"],
        "scrollbar-background": _P["bg"],
    },
)

CUSTOM_THEMES = (ORBITA,)
