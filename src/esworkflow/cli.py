"""The `es` command line. A thin layer over the library."""

import click

from esworkflow import __version__


@click.group(name="es")
@click.version_option(__version__, prog_name="es", message="%(version)s")
def cli() -> None:
    """EsWorkflow: a local brain for coding agents."""


def main() -> None:
    cli()
