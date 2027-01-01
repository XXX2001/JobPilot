# Deployment and install

JobPilot runs on your own computer, for one person. It has no authentication, so it stays on loopback
([security](architecture/security.md#access-boundary)).

- **Native (default):** `./jobpilot`, see [Run it](../README.md#run-it) and
  [runtime](architecture/runtime.md#commands). It needs Linux or macOS.
- **Docker:** [optional Docker setup](docker.md). It has its own supervised Chrome with a
  password-protected view.

## Setup scripts

| System | Command |
| --- | --- |
| Linux, macOS | `bash scripts/setup.sh` |
| Windows (PowerShell) | `.\scripts\setup.ps1` |

`scripts/setup.sh` copies `.env.example` to `.env`, empties the placeholder credentials, asks for a
provider (local OpenAI-compatible server, OpenAI-compatible service, or Anthropic) and writes a
`CREDENTIAL_KEY`. It asks before it overwrites an existing `.env`. Choosing a model without a key, such
as the Claude or Codex program, is described in [language models](llm-providers.md).

Keep `.env` with your data: a lost `CREDENTIAL_KEY` makes stored secrets unreadable
([the encryption key](architecture/security.md#the-encryption-key)).

## Installers

`scripts/install.sh` (Linux, macOS) bundles the installation and needs no sudo. It installs `uv` and
Python 3.12, checks Node.js, installs the Python packages and the test browsers, downloads Tectonic,
builds the frontend, creates the data folders with an example CV, runs the setup script and creates
a `start-jobpilot.sh` launcher and a desktop shortcut. A failed browser, Tectonic or frontend step
warns and does not stop the run. `scripts/install.ps1` is the Windows counterpart; what it does is not
established here. `./jobpilot` does not run on Windows ([runtime](architecture/runtime.md#known-limits)).

`start.py` is a second, simpler launcher. It stops when the port is in use.

## Data and backups

Everything the app stores is in the data folder ([data folder](architecture/runtime.md#data-folder)).
`scripts/backup_db.py` copies the database
([backups](architecture/configuration-and-database.md#backups)).
