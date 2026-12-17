# Assistant skill template

`SKILL.template.md` describes computer-controller for an AI assistant: the address, health checks, start and stop,
every module's endpoints with their request and reply shapes and error codes, which module fits which job, and
safety rules. You turn it into your own assistant's skill or instructions file.

Fill every `{{PLACEHOLDER}}`. They mark only what you decide (names, the repo path, your safety rules); the rest
describes the app as it is.

## As a Claude Code skill

1. Copy `SKILL.template.md` to `~/.claude/skills/<name>/SKILL.md`.
2. Fill the placeholders, including `name` and `description` in the frontmatter.

## As an instructions file for another assistant

1. Copy the content into the file your assistant reads (for example `CLAUDE.md` or `AGENTS.md`).
2. Delete the frontmatter block at the top and fill the placeholders.

## Let an AI fill it in

You can ask your assistant to do it, for example: "Read `templates/assistant-skill/SKILL.template.md`, ask me
about each placeholder, and write the result as my skill."
