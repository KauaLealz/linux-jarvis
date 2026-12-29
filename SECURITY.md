# Security

Jarvis reads text from anywhere and has hands on your computer, so the code, not the
model, holds every action: each tool asks the permission engine first
(`src/linux_jarvis/policy`), loosening a permission needs a click on the screen, and
requests that come from Jarvis's own processes cannot loosen anything.

## Reporting a vulnerability

Please report it **privately**, never in a public issue, pull request or discussion:

1. On GitHub, open the repository's **Security** tab and choose **Report a
   vulnerability** (private vulnerability reporting).
2. Say what an attacker can do, the steps to reproduce, and the version
   (`jarvis status --json` shows it). Attach `jarvis doctor --report` if you can; it
   contains no personal data. Do not send real tokens, passwords or recordings.

What happens next: we confirm we got the report, work on a fix in a private advisory,
release it, and then publish the advisory with credit to you, unless you prefer to stay
anonymous. Please give us a reasonable time to ship the fix before you talk about it in
public.

## Supported versions

Only the latest release gets security fixes. `jarvis update` installs it and rolls back
if the new version does not start.

## In scope

Anything that lets content Jarvis reads (a web page, an e-mail, a message, a document, a
meeting, an MCP server's answer) or another local program make it act beyond what the
permission engine allows. For example:

- an action that runs without the question the mode requires, or a question that hides
  the real command, recipient or content;
- loosening a permission, the mode or `apps.toml` without the user's click;
- reading what must never be read: SSH keys, the keyring, browser passwords, vault
  secrets, blocked apps, private windows;
- a secret or personal data written to the log, memory, `doctor --report` or sent off the
  PC beyond the table in the README's “Privacy” section;
- escaping the read-only box of `run`.

## Out of scope

These limits are documented, not bugs:

- a malicious program already running as your user;
- people speaking near the microphone while the screen is unlocked;
- a click by position whose effect the button's name does not reveal (payments and sudo
  always stay with the user for this reason);
- problems in Claude Code, your MCP servers or other third-party software. Report those
  to their own projects.
