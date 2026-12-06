"""One-shot CDP drag input between DOM-observed source and drop target.

Canvas is a destination only when the snapshot identified that DOM canvas as a
drop zone. Its hit-tested centre can be used; unobserved shapes/pixels within it
cannot be inferred as arbitrary source or destination coordinates.
"""

import json
import time

_RESOLVE_DRAG = """(action => {
  const cache=window.__jevFast;
  const source=cache?.nodes.get(action.node), destination=cache?.nodes.get(action.target_node);
  const usable=e=>e?.isConnected && !cache.blocked(e) &&
    e.checkVisibility({checkOpacity:true,checkVisibilityCSS:true});
  if (!usable(source) || !usable(destination)) return null;
  const point=e=>cache.point(e);
  const from=point(source), to=point(destination);
  if (!from || !to || source===destination || Math.hypot(from.x-to.x,from.y-to.y)<5) return null;
  return {from,to};
})"""


def perform_drag(call, evaluate, action):
    """Dispatch exactly one left-button drag from observed source to observed destination.

    ``call(method, **params)`` sends a CDP command and ``evaluate(expression)`` returns
    a by-value Runtime.evaluate result (raising StalePage on context loss). The caller
    checks page freshness, including *both* endpoint guards, before invoking this.

    CDP mouse movement generates native pointer/mouse events and, for HTML ``draggable``
    sources, Chrome's native dragstart/dragenter/dragover/drop/dragend and DataTransfer.
    Two moves before the destination ensure native HTML5 dragstart can be initiated.
    We deliberately do not synthesize an untrusted DragEvent or retry a failed
    drop: either could be a second, potentially mutating attempt. Canvas pixels
    are not inferred or dragged to blindly.
    """
    if action.get("kind") != "drag" or any(type(action.get(key)) is not int for key in ("node", "target_node")):
        raise ValueError("Drag endpoints must be observed node IDs")
    # Import when invoked so browser.py can import this helper without a cycle.
    from .browser import StalePage

    if any(key in action for key in ("source_anchor", "target_anchor")):
        raise ValueError("Drag coordinates must come from observed DOM elements")
    points = evaluate(_RESOLVE_DRAG + "(" + json.dumps(action) + ")")
    if points is None:
        raise StalePage("Drag endpoint changed or is covered. Observe again.")

    start, end = points["from"], points["to"]
    x0, y0 = start["x"], start["y"]
    x1, y1 = end["x"], end["y"]
    call("Input.dispatchMouseEvent", type="mouseMoved", x=x0, y=y0, buttons=0)
    # A fresh Chrome window can emit a startup hover while input is arriving.
    # Let that hover settle before beginning the single native gesture.
    time.sleep(0.03)
    x, y = x0, y0
    pressed = True
    try:
        call("Input.dispatchMouseEvent", type="mousePressed", x=x0, y=y0,
             button="left", buttons=1, clickCount=1)
        time.sleep(0.02)
        # Initial steps cross Chrome's drag threshold before entering the drop zone;
        # subsequent steps expose pointermove/dragover to intermediate page handlers.
        for step in range(1, 13):
            fraction = step / 12
            next_x, next_y = x0 + (x1 - x0) * fraction, y0 + (y1 - y0) * fraction
            call("Input.dispatchMouseEvent", type="mouseMoved", x=next_x, y=next_y,
                 button="left", buttons=1)
            x, y = next_x, next_y
            time.sleep(0.015)
        # A failed CDP response might still mean release happened. Never repeat it.
        pressed = False
        call("Input.dispatchMouseEvent", type="mouseReleased", x=x1, y=y1,
             button="left", buttons=0, clickCount=1)
    except Exception as error:
        # Never replay the action. Release a button still known to be held so a
        # subsequent unrelated input does not accidentally finish this gesture.
        if pressed:
            try:
                call("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y,
                     button="left", buttons=0, clickCount=1)
            except Exception:
                pass
        raise RuntimeError("Drag input was interrupted; inspect the page before another action.") from error
