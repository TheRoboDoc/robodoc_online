from dataclasses import asdict
from pathlib import Path

import click
from flask import Flask, Response, abort, jsonify, request, url_for

from file_responses import serve_file
from releases import (
    Artifact,
    Release,
    SourceFiles,
    artifact_parts,
    latest_release,
    publish_release,
    read_release,
    read_signed_publication,
)
from signed_updates import publish_avsp_release


ARTIFACT_ARGUMENT: tuple[type[str], click.Path] = (
    str, click.Path(exists=True, dir_okay=False, path_type=Path),
)


def artifact_url(release: Release, artifact: Artifact) -> str:
    '''Build a public URL for a versioned download.'''
    return url_for(
        "download_artifact",
        program=release.program,
        version=release.version,
        target=artifact.target,
        filename=artifact.filename,
    )


def _feed_error(message: str, status: int) -> Response:
    response: Response = jsonify(error=message)
    response.status_code = status
    response.cache_control.no_store = True
    return response


def register_downloads(app: Flask) -> None:
    '''Register read-only download routes and local publication commands.'''
    root: Path = app.config["RELEASES_DIR"]
    app.jinja_env.globals["artifact_url"] = artifact_url

    @app.get("/downloads/avsp/signed-latest.json")
    def avsp_signed_manifest() -> Response:
        '''Serve the published envelope byte for byte.'''
        try:
            publication: tuple[str, bytes] | None = read_signed_publication(root)
        except (OSError, ValueError, RecursionError) as error:
            app.logger.warning("The signed AVSP release could not be read (%s).", type(error).__name__)
            return _feed_error("Signed AVSP release is temporarily unavailable.", 503)
        if publication is None:
            return _feed_error("No signed AVSP release found.", 404)

        response: Response = Response(publication[1], mimetype="application/json")
        response.cache_control.no_cache = True
        response.cache_control.no_transform = True
        return response

    @app.get("/downloads/<program>/latest.json")
    def update_manifest(program: str) -> Response:
        '''List the active artifacts for a program.'''
        release: Release | None = latest_release(root, program)
        if release is None:
            return _feed_error("No release found.", 404)

        response: Response = jsonify(
            schema_version=1,
            program=release.program,
            name=release.name,
            version=release.version,
            artifacts=[
                {**asdict(artifact), "url": artifact_url(release, artifact)}
                for artifact in release.artifacts
            ],
        )
        response.cache_control.no_cache = True
        response.add_etag()
        return response.make_conditional(request)

    @app.get("/downloads/<program>/<version>/<target>/<filename>")
    def download_artifact(program: str, version: str, target: str, filename: str) -> Response:
        '''Download a file explicitly listed in the version's release metadata.'''
        release: Release | None = read_release(root, program, version)
        if release is None:
            abort(404)

        artifact: Artifact | None = next(
            (item for item in release.artifacts if item.target == target and item.filename == filename),
            None,
        )
        if artifact is None:
            abort(404)

        response: Response = serve_file(
            root,
            artifact_parts(release, artifact),
            "application/octet-stream",
            attachment=True,
            checksum=artifact.sha256,
            expected_size=artifact.size_bytes,
        )
        response.cache_control.immutable = True
        response.cache_control.no_transform = True
        return response

    @app.cli.command("publish-release")
    @click.argument("program")
    @click.argument("version")
    @click.option("--name", required=True, help="Program name shown on the Downloads page.")
    @click.option(
        "--artifact",
        "sources",
        type=ARTIFACT_ARGUMENT,
        required=True,
        multiple=True,
        help="A target and a file, such as --artifact win-x64 MyTool.zip.",
    )
    def publish_program_release(program: str, version: str, name: str, sources: SourceFiles) -> None:
        '''Publish a version and make it the latest release for PROGRAM.'''
        try:
            release: Release = publish_release(root, program, version, name, sources)
        except (OSError, ValueError) as error:
            raise click.ClickException(str(error)) from error

        click.echo(f"Published {release.name} {release.version}.")
        click.echo(f"Update feed: /downloads/{release.program}/latest.json")

    @app.cli.command("publish-avsp-release")
    @click.argument("version")
    @click.option("--envelope", required=True, type=click.Path(exists=True, dir_okay=False, path_type=Path))
    @click.option("--trusted-keys", required=True, type=click.Path(exists=True, dir_okay=False, path_type=Path))
    @click.option(
        "--artifact",
        "sources",
        type=ARTIFACT_ARGUMENT,
        multiple=True,
        help="A signed target and its file. Omit when the version's files are already published.",
    )
    def publish_signed_release(version: str, envelope: Path, trusted_keys: Path, sources: SourceFiles) -> None:
        '''Verify and activate an AVSP release signed on the release machine.'''
        try:
            release: Release = publish_avsp_release(root, version, envelope, trusted_keys, sources)
        except (OSError, ValueError) as error:
            raise click.ClickException(str(error)) from error
        click.echo(f"Published signed AVSP {release.version}.")
        click.echo("Update feed: /downloads/avsp/signed-latest.json")
