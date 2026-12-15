from typing import Any, NotRequired, TypedDict, cast

from flask import Flask, current_app

from idms.common.irods.config import iRODSConfig


class WebEnv(TypedDict, total=False):
    minilims_db: str
    jobs_db: str
    search_db: str
    external_url: str
    refdata_collection: str
    accounting_api_url: str
    features: list[str]
    sites_and_clusters: dict[str, Any]
    lsf_queues: list[str]
    webdav_server: str

class EnvEntry(TypedDict):
    default: NotRequired[bool]
    irods_config: iRODSConfig
    web_config: WebEnv

class AppConfig(TypedDict):
    IRODS_ENVS: dict[str, EnvEntry]

def get_flask_config(app: Flask | None = None) -> AppConfig:
    return cast(AppConfig, (app or current_app).config)