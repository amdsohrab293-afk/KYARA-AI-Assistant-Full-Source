# Kyara skills

Each skill is a folder in here containing a `SKILL.md` file. The file starts with YAML frontmatter holding a `name` and a `description`, and the body holds the instructions Kyara should follow when the skill applies.

```
.opencode/skills/
  my-skill/
    SKILL.md
```

```markdown
---
name: my-skill
description: One line saying when Kyara should use this skill.
---

Instructions for Kyara go here.
```

opencode discovers skills automatically at `<project>/.opencode/skills`, so dropping a new folder here is enough. No code change and no restart of the backend logic is needed; Kyara picks the skill up on the next request. `GET /api/skills` lists whatever is currently discoverable.
