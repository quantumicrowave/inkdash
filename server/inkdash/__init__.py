"""inkdash: server-rendered dashboards for the Xteink X4.

Public API for plugins:
    from inkdash import Widget, register, Canvas
"""
from .canvas import Canvas
from .plugins import Widget, register

__all__ = ["Widget", "register", "Canvas"]
