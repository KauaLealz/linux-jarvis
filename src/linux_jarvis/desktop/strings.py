# ruff: noqa: E501 - one translated sentence per line
"""User-facing strings of the desktop module (notification, doctor, status, questions)."""

from __future__ import annotations

from linux_jarvis import i18n

i18n.register(
    "desktop",
    {
        "en": {
            "desktop.newapp.title": "New app: {app}",
            "desktop.newapp.body": "May {name} read and use {app}? You answer once; change it later with {slug} apps.",
            "desktop.newapp.allow": "Allow",
            "desktop.newapp.on_request": "Only when I ask",
            "desktop.newapp.block": "Block",
            "desktop.doctor.tree": "Accessibility tree",
            "desktop.doctor.tree.ok": "{count} apps describe their windows.",
            "desktop.doctor.tree.off": "The accessibility bus does not answer, so no window can be read.",
            "desktop.doctor.tree.fix": "Log out and back in; if it persists, reinstall at-spi2-core.",
            "desktop.doctor.portal": "Mouse and keyboard (remote desktop portal)",
            "desktop.doctor.portal.ok": "Available{token}.",
            "desktop.doctor.portal.token": "; already authorized",
            "desktop.doctor.portal.off": "Not available: only elements with their own actions can be used.",
            "desktop.doctor.portal.fix": "Install xdg-desktop-portal-gnome; the first use asks you once.",
            "desktop.doctor.chromium": "Chrome and Electron apps",
            "desktop.doctor.chromium.ok": "Every open Chromium-based app can be read.",
            "desktop.doctor.chromium.off": "{apps} show almost nothing to the accessibility tree.",
            "desktop.doctor.chromium.fix": "Close them and open them through {name} (it adds --force-renderer-accessibility), or add that flag to their launcher.",
            "desktop.status.waiting": "{count} new app(s) waiting for your answer: {apps}",
            "desktop.status.no_tree": "the accessibility tree does not answer",
            "desktop.form.check": "Check on screen",
            "desktop.form.mail_unread": "The recipients, subject or text could not be read from the window. Look at the message before answering.",
            "desktop.form.event_unread": "The title, date or time could not be read from the window. Look at the event before answering.",
        },
        "pt": {
            "desktop.newapp.title": "App novo: {app}",
            "desktop.newapp.body": "O {name} pode ler e usar o {app}? Você responde uma vez só; mude depois com {slug} apps.",
            "desktop.newapp.allow": "Liberar",
            "desktop.newapp.on_request": "Só quando eu pedir",
            "desktop.newapp.block": "Bloquear",
            "desktop.doctor.tree": "Árvore de leitura",
            "desktop.doctor.tree.ok": "{count} apps descrevem as janelas.",
            "desktop.doctor.tree.off": "O barramento de leitura não responde, então nenhuma janela pode ser lida.",
            "desktop.doctor.tree.fix": "Saia e entre de novo na sessão; se continuar, reinstale o at-spi2-core.",
            "desktop.doctor.portal": "Mouse e teclado (portal de acesso remoto)",
            "desktop.doctor.portal.ok": "Disponível{token}.",
            "desktop.doctor.portal.token": "; já autorizado",
            "desktop.doctor.portal.off": "Indisponível: só elementos com ação própria podem ser usados.",
            "desktop.doctor.portal.fix": "Instale o xdg-desktop-portal-gnome; o primeiro uso pergunta uma vez.",
            "desktop.doctor.chromium": "Chrome e apps Electron",
            "desktop.doctor.chromium.ok": "Todos os apps baseados no Chromium abertos podem ser lidos.",
            "desktop.doctor.chromium.off": "{apps} quase não aparecem na leitura.",
            "desktop.doctor.chromium.fix": "Feche e abra pelo {name} (ele acrescenta --force-renderer-accessibility), ou ponha essa opção no lançador.",
            "desktop.status.waiting": "{count} app(s) novo(s) esperando sua resposta: {apps}",
            "desktop.status.no_tree": "a árvore de leitura não responde",
            "desktop.form.check": "Confira na tela",
            "desktop.form.mail_unread": "Não deu para ler os destinatários, o assunto ou o texto na janela. Olhe a mensagem antes de responder.",
            "desktop.form.event_unread": "Não deu para ler o título, a data ou o horário na janela. Olhe o evento antes de responder.",
        },
    },
)
