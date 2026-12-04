"""Canales de avisos de Discord: eventos del mundo enviados por webhook a uno o varios canales.

Configuración: ``ATALAYA_DISCORD_FEEDS`` (ver ``config.py`` y el README). Uso desde la línea de comandos:
``python -m atalaya.cli feeds check|preview|test|run|status``.
"""
from . import areas
from .config import EVENTS, ConfigError, FeedsConfig, load
from .engine import Runner, describe, prune, send_test

__all__ = ["EVENTS", "ConfigError", "FeedsConfig", "Runner", "describe", "load", "prune", "send_test"]
