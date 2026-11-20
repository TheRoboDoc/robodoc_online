from os import fstat, stat_result
from pathlib import Path
from typing import BinaryIO

from flask import Response, abort, request, send_file

from site_files import open_regular_file


def serve_file(
    root: Path,
    parts: tuple[str, ...],
    mimetype: str,
    *,
    attachment: bool = False,
    checksum: str | None = None,
    expected_size: int | None = None,
) -> Response:
    '''Serve the validated open file, including HEAD, ranges, and conditional requests.'''
    try:
        stream: BinaryIO = open_regular_file(root, *parts)
    except OSError:
        abort(404)

    try:
        details: stat_result = fstat(stream.fileno())
        if expected_size is not None and details.st_size != expected_size:
            abort(404)

        etag: str = checksum or f"{details.st_ino:x}-{details.st_size:x}-{details.st_mtime_ns:x}-{details.st_ctime_ns:x}"
        response: Response = send_file(
            stream,
            mimetype=mimetype,
            as_attachment=attachment,
            download_name=parts[-1],
            conditional=False,
            etag=etag,
            last_modified=details.st_mtime,
            max_age=31_536_000 if checksum else None,
        )
        response.content_length = details.st_size
        return response.make_conditional(request.environ, accept_ranges=True, complete_length=details.st_size)
    except BaseException:
        stream.close()
        raise
