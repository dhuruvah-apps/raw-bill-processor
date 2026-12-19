from typing import Any

class PhaseSecret:
    key: str
    value: str

class GetAllSecretsOptions:
    env_name: str
    app_name: str | None
    app_id: str | None
    tag: str | None
    secret_path: str

    def __init__(
        self,
        env_name: str,
        app_name: str | None = None,
        app_id: str | None = None,
        tag: str | None = None,
        secret_path: str = "/",
    ) -> None: ...

class Phase:
    def __init__(self, init: bool = True, pss: str | None = None, host: str | None = None) -> None: ...
    def get_all_secrets(self, options: GetAllSecretsOptions) -> list[PhaseSecret]: ...
