import unittest
from unittest.mock import patch

from app.config import settings
from app.main import cli


class MainCliTests(unittest.TestCase):
    def test_windows_subprocess_capable_server_does_not_use_reload_supervisor(self):
        with patch("uvicorn.run") as run:
            cli()

        run.assert_called_once_with(
            "app.main:app",
            host=settings.server_host,
            port=settings.server_port,
            reload=False,
        )


if __name__ == "__main__":
    unittest.main()
