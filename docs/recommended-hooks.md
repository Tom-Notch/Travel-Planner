# Recommended Claude Code hooks for Travel-Planner

`.claude/` is gitignored per the source-vs-cache split. Set these up locally
on each machine. Drop the JSON below into `~/.claude/settings.json` (global)
or `<repo>/.claude/settings.json` (project-local).

## v1 — minimal

```json
{
  "hooks": {
    "PostToolUse": [
      {
        "matcher": "Edit|Write",
        "command": "if echo \"$FILE_PATH\" | grep -q '^plans/'; then travel-planner build --quiet 2>/dev/null || true; fi",
        "description": "Rebuild static output whenever a plan file is edited."
      }
    ],
    "Stop": [
      {
        "command": "echo '— session done — open the planner: travel-planner serve --open'",
        "description": "Reminder at session end."
      }
    ]
  }
}
```

## v2 — geocode-on-write (recommended once Google Maps key is set)

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Write",
        "command": "if echo \"$FILE_PATH\" | grep -E 'plans/.*/days/.*\\.yaml' >/dev/null; then python -m travel_planner.utils.validate_day \"$FILE_PATH\" || exit 2; fi",
        "description": "Block writes to day files that reference a place_id with no coords. Validator runs maps_geocode and fills coords before allowing the write."
      }
    ]
  }
}
```

## v3 — session diff (surfaces what changed)

```json
{
  "hooks": {
    "Stop": [
      {
        "command": "travel-planner snapshot diff $LAST_SNAPSHOT active 2>/dev/null || true",
        "description": "Show what items were added/removed/moved this session."
      }
    ]
  }
}
```

## Why hooks aren't committed

Hooks shape per-developer workflow. Different machines have different paths
(conda envs, npm globals), different terminals, different timing tolerances.
Committing them would break on someone else's box. Document them; let users
opt in.
