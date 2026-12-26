"""The texts shown on each site, made from release/settings.json. One homepage link per site."""

from __future__ import annotations

import html
import json

from project import Settings


def _docker_command(settings: Settings, env: tuple[str, ...]) -> str:
    lines = ["docker run --rm -i", *(f"  -e {item}" for item in env), f"  {settings.image_ref}"]
    return " \\\n".join(lines) if env else f"docker run --rm -i {settings.image_ref}"


def docker_overview(settings: Settings) -> str:
    """Markdown for the overview page on Docker Hub."""
    client = {
        "mcpServers": {
            settings.package: {
                "command": "docker",
                "args": ["run", "--rm", "-i", settings.image_ref],
            }
        }
    }
    parts = [
        f"# {settings.name}",
        settings.about,
        "## Run it",
        "The server speaks the Model Context Protocol over standard input and output, "
        f"so keep `-i`. {settings.sample_mode}",
        f"```bash\n{_docker_command(settings, ())}\n```",
        "In an MCP client such as Claude Desktop:",
        f"```json\n{json.dumps(client, indent=2)}\n```",
    ]
    if settings.live_env:
        parts += ["## Use your own data", "You need:"]
        parts.append("\n".join(f"- {item}" for item in settings.needs))
        parts.append(
            "Set the variables in your shell. `-e NAME` without a value passes them on "
            "without writing them into the command."
        )
        parts.append(f"```bash\n{_docker_command(settings, settings.live_env)}\n```")
    parts += [
        "## About the image",
        "- Tags: one per release, for example `1.2.3`, and `latest`\n"
        "- Platforms: `linux/amd64` and `linux/arm64`\n"
        "- Runs as a user without root rights (uid 10001) and opens no port",
        "## Links",
        f"- [Source code, all settings and issues]({settings.github})",
        f"Maintained by [{settings.maintainer}]({settings.homepage})",
    ]
    return "\n\n".join(parts) + "\n"


def docker_labels(settings: Settings, *, version: str, revision: str, created: str) -> str:
    """OCI labels, one per line."""
    labels = {
        "title": settings.name,
        "description": settings.short_text,
        "url": settings.github,
        "source": settings.github,
        "documentation": f"{settings.github}#readme",
        "version": version,
        "revision": revision,
        "created": created,
        "licenses": settings.licence,
        "vendor": settings.organisation,
    }
    return "\n".join(f"org.opencontainers.image.{key}={value}" for key, value in labels.items())


def conda_description(settings: Settings) -> str:
    """Plain description of the conda package; the link is in the package's home field."""
    channels = f"conda install -c conda-forge {settings.account}::{settings.package}"
    return f"{settings.about}\n\n{settings.sample_mode}\n\nInstall: {channels}"


def zenodo_description(settings: Settings) -> str:
    """HTML description of the Zenodo record."""
    needs = "".join(f"<li>{html.escape(item)}</li>" for item in settings.needs)
    intro = "To use your own data you need:" if settings.sample_mode else "You need:"
    sample = f"<p>{html.escape(settings.sample_mode)}</p>" if settings.sample_mode else ""
    return (
        f"<p>{html.escape(settings.about)}</p>"
        f"{sample}"
        f"<p>How to use it:</p><pre>{html.escape(settings.usage)}</pre>"
        + (f"<p>{intro}</p><ul>{needs}</ul>" if needs else "")
        + f'<p><a href="{html.escape(settings.github)}">Source code</a></p>'
        + f'<p>Maintained by <a href="{html.escape(settings.homepage)}">'
        + f"{html.escape(settings.maintainer)}</a></p>"
    )
