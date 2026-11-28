# Contributing

The project is maintained by ID42 Studio and accepts external contributions
under the Apache-2.0 license.

```bash
uv sync --dev
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run pyright
```

- Use [Conventional Commits](https://www.conventionalcommits.org/).
- Add user-visible changes to `CHANGELOG.md` under `[Unreleased]`.
- Do not weaken allow-lists, the unlink ban, or operation-id handling to make a
  test pass.
- Code and comments are in English.

Participation is governed by the [Contributor Covenant](https://www.contributor-covenant.org/version/2/1/code_of_conduct/).
Report conduct issues to **talkid42studio@gmail.com**.
