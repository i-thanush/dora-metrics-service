"""Entry point: python -m dora_service"""

import os

import uvicorn


def main() -> None:
    uvicorn.run(
        "dora_service.app:create_app",
        factory=True,
        host=os.getenv("DORA_HOST", "0.0.0.0"),  # noqa: S104 - container entrypoint
        port=int(os.getenv("DORA_PORT", "8000")),
        access_log=False,  # the app logs one structured line per request
        proxy_headers=True,
    )


if __name__ == "__main__":
    main()
