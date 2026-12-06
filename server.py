"""Start the loopback-only Python HTTP course service."""

from __future__ import annotations

import argparse
from http.server import HTTPServer

from http_api import make_handler
from task_store import TaskStore


class CourseHTTPServer(HTTPServer):
    allow_reuse_address = True


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", default="./study-tasks.json", help="course-owned JSON data file")
    parser.add_argument("--port", type=int, default=8088, help="loopback TCP port (default: 8088)")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    return args


def main() -> None:
    args = parse_args()
    store = TaskStore(args.data)
    server = CourseHTTPServer(("127.0.0.1", args.port), make_handler(store))
    print(f"Serving http://127.0.0.1:{args.port} with data at {store.path}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Stopping local course service", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
