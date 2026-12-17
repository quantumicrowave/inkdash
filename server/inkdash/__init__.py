"""inkdash: server-rendered dashboards for the Xteink X4.

Public API for plugins:
    from inkdash import Widget, register, Canvas, register_source
"""
from .canvas import Canvas
from .plugins import Widget, register
from .sources import register_source

__all__ = ["Widget", "register", "Canvas", "register_source"]
