# Command Registration

`scripts/register-discord-commands.py` discovers every
`modules/*/module.manifest.json`, merges the installed module command
schemas, and sends a Discord bulk overwrite. Before registering, it validates
module manifests, route maps, command schemas, Lambda folders, error
schemas, and Terraform folders.

To register only the modules that were selected for a build and deployment,
repeat `--module-path` with the same paths:

```bash
python3 scripts/register-discord-commands.py \
  --module-path modules/nitrado-core \
  --module-path modules/ark-survival-evolved
```

This is a Discord bulk overwrite containing only the selected modules' command
schemas. With no module selection, every installed module is included.

## Validate without calling Discord

```bash
python3 scripts/register-discord-commands.py --validate-only
```

## Register commands

Guild-scoped registration is instant — use it while iterating:

```bash
DISCORD_BOT_TOKEN="your-bot-token" \
DISCORD_APPLICATION_ID="your-app-id" \
DISCORD_GUILD_ID="your-guild-id" \
python3 scripts/register-discord-commands.py
```

Global registration (omit the guild id):

```bash
DISCORD_BOT_TOKEN="your-bot-token" \
DISCORD_APPLICATION_ID="your-app-id" \
python3 scripts/register-discord-commands.py --global
```

Pass `--commands-file <path>` only when intentionally registering a custom
schema. It cannot be combined with `--module-path`. Use `--skip-validation` if
you intentionally want a partial manifest.

## Remove commands

Clear guild-scoped commands:

```bash
DISCORD_BOT_TOKEN="your-bot-token" \
DISCORD_APPLICATION_ID="your-app-id" \
DISCORD_GUILD_ID="your-guild-id" \
python3 scripts/remove-discord-commands.py
```

Clear global commands:

```bash
DISCORD_BOT_TOKEN="your-bot-token" \
DISCORD_APPLICATION_ID="your-app-id" \
python3 scripts/remove-discord-commands.py --global
```

## Inspect the merged route map

```bash
python3 scripts/print-module-route-map.py commands
python3 scripts/print-module-route-map.py components
```

## Convenience env file

Copy `.env.example` to `.env` if you want a local place to keep Discord
command registration values.

## Discord API version

Discord REST calls default to API version `10`, which is currently the
latest available version in Discord's official API reference. Set
`DISCORD_API_VERSION` to use a different version, or set
`DISCORD_API_BASE_URL` to override the full API base URL for local tests
(the base-URL override takes precedence).

Use `--global` to register globally even when `DISCORD_GUILD_ID` is set. It cannot be combined with `--guild-id`.
