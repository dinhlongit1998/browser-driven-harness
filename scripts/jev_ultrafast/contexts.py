"""Observe and operate in child browsing contexts through code-owned CDP frame identities.

`FrameContexts` takes a CDP caller bound to the *tab* session. The snapshot source is the
same JavaScript expression used for the main document; its node cache lives in an isolated
world for each child frame. No page-provided selector, coordinate, or JavaScript is used.
The caller must pass a frame-bound `call_for(ref)` to `browser_operation` for actions from
that frame, and use `fresh(ref)` in addition to the snapshot's normal page/guard check.
"""

from dataclasses import dataclass

from .context import limit_snapshot


class FrameGone(ValueError):
    """A frame, its owner element, or its execution world was replaced."""


# This is deliberately independent of the tab's __jevFast state. An iframe owner
# must remain attached, unobscured and associated with the exact observed frame.
_OWNER_POINT = """function(point) {
  if (!this.isConnected || !['IFRAME','FRAME'].includes(this.tagName) ||
      !this.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}) ||
      this.closest('[inert],[aria-hidden="true"]')) return false;
  let hit=document.elementFromPoint(point.x,point.y);
  while (hit?.shadowRoot) {
    const inner=hit.shadowRoot.elementFromPoint(point.x,point.y);
    if (!inner || inner===hit) break;
    hit=inner;
  }
  return hit===this || this.contains(hit);
}"""


@dataclass(frozen=True)
class FrameRef:
    frame_id: str
    session: str
    context_id: int
    epoch: float
    url: str
    # (parent frame id, parent CDP session, owner's backend node id), outermost first.
    owners: tuple[tuple[str, str, int], ...]


@dataclass(frozen=True)
class FrameSnapshot:
    ref: FrameRef
    page: dict


class FrameContexts:
    """Discover child frames and bind execution to their isolated worlds.

    `call(method, **params)` is bound to the tab's own CDP session; every same-process
    frame uses it. `remote()` lazily returns the route for out-of-process frames (see
    frame_transport): the backend's existing browser connection, never a new one.
    This never attaches to an iframe target unless its frame id was discovered under
    this tab's DOM/frame tree.
    """

    def __init__(self, call, session, snapshot_source, *, remote=None):
        self.call = call
        self.session = session
        self.source = snapshot_source
        self._remote_factory = remote
        self._remote = None
        self._attached = {}  # target/frame id -> flattened child session id
        self.omitted_frames = 0

    @classmethod
    def for_browser(cls, browser, snapshot_source):
        from . import frame_transport

        return cls(browser.call, browser.session, snapshot_source,
                   remote=lambda: frame_transport.route_for(browser))

    def _send(self, session, method, **params):
        if session == self.session:
            return self.call(method, **params)
        if self._remote is None:
            raise FrameGone("Unknown frame session")
        return self._remote.send(session, method, **params)

    def _world(self, session, frame_id):
        try:
            return self._send(session, "Page.createIsolatedWorld", frameId=frame_id,
                              worldName="jev-frame-context", grantUniveralAccess=False)["executionContextId"]
        except Exception as error:
            # The parent session cannot create a world in a remote renderer.
            if self._remote_factory is None:
                raise FrameGone("Out-of-process frame requires a child-session transport") from error
            child = self._attached.get(frame_id)
            if child is None:
                if self._remote is None:
                    self._remote = self._remote_factory()
                # Only a frame ID obtained from a parent frame tree or its DOM owner gets here.
                # Enumerating targets also makes a just-swapped remote frame attachable.
                targets = self._remote.send(None, "Target.getTargets").get("targetInfos", [])
                if not any(t.get("targetId") == frame_id and t.get("type") == "iframe" for t in targets):
                    raise FrameGone("Observed remote frame target is not available yet") from error
                child = self._remote.attach(frame_id)
                self._attached[frame_id] = child
            try:
                context = self._send(child, "Page.createIsolatedWorld", frameId=frame_id,
                                     worldName="jev-frame-context", grantUniveralAccess=False)
                return context["executionContextId"], child
            except Exception as child_error:
                raise FrameGone("Frame navigated or child target detached") from child_error

    def _eval(self, session, context_id, expression):
        result = self._send(session, "Runtime.evaluate", expression=expression,
                            contextId=context_id, returnByValue=True)
        if result.get("exceptionDetails"):
            raise FrameGone("Frame document changed during evaluation")
        return result.get("result", {}).get("value")

    def _children(self, session, frame_id):
        """Find real iframe owners in this frame (including open shadow roots).

        Evaluate only code-owned traversal in the frame's isolated world. CDP
        DOM.describeNode supplies each browser-generated frame ID and owner
        backend ID, so neither an iframe name nor its URL is trusted for routing.
        """
        world = self._world(session, frame_id)
        if isinstance(world, tuple):
            world, session = world
        found = self._send(session, "Runtime.evaluate", contextId=world,
                           expression="""(() => {
  const frames=[];
  const walk=root=>{
    frames.push(...root.querySelectorAll('iframe,frame'));
    for(const e of root.querySelectorAll('*')) if(e.shadowRoot) walk(e.shadowRoot);
  };
  walk(document);
  return frames;
})()""", returnByValue=False, objectGroup="jev-frame-scan")
        array_id = found.get("result", {}).get("objectId")
        if not array_id:
            return
        try:
            members = self._send(session, "Runtime.getProperties", objectId=array_id,
                                 ownProperties=True).get("result", [])
            for member in members:
                if not member["name"].isdigit():
                    continue
                element_id = member.get("value", {}).get("objectId")
                if not element_id:
                    continue
                node = self._send(session, "DOM.describeNode", objectId=element_id)["node"]
                child_id = node.get("frameId")
                if child_id and node.get("backendNodeId"):
                    yield child_id, node["backendNodeId"], session
        finally:
            self._send(session, "Runtime.releaseObjectGroup", objectGroup="jev-frame-scan")

    def observe_frames(self, *, max_frames=64, goal=None):
        """Return independent child snapshots, each with its own namespace and guards.

        A frame that navigates or is detached while enumerating is skipped. The
        parent must leave each action's numeric `node` unchanged within its frame,
        while using `ref` to disambiguate nodes across documents.
        """
        self.omitted_frames = 0
        root = self._send(self.session, "Page.getFrameTree")["frameTree"]["frame"]["id"]
        pending = [(root, self.session, ())]
        seen = {root}
        result = []
        while pending and len(seen) <= max_frames:
            parent_id, parent_session, ancestors = pending.pop(0)
            try:
                children = list(self._children(parent_session, parent_id))
            except (FrameGone, KeyError, RuntimeError):
                self.omitted_frames += 1
                continue
            for frame_id, owner, owner_session in children:
                if frame_id in seen:
                    continue
                if len(seen) >= max_frames:
                    self.omitted_frames += 1
                    continue
                seen.add(frame_id)
                chain = ancestors + ((parent_id, owner_session, owner),)
                try:
                    context = self._world(owner_session, frame_id)
                    if isinstance(context, tuple):
                        context_id, child_session = context
                    else:
                        context_id, child_session = context, owner_session
                    identity = self._eval(child_session, context_id,
                                          "[performance.timeOrigin,location.href]")
                    if not identity or not isinstance(identity[0], (int, float)):
                        self.omitted_frames += 1
                        continue
                    page = self._eval(child_session, context_id, self.source)
                    if not isinstance(page, dict):
                        self.omitted_frames += 1
                        continue
                    limit_snapshot(page, goal)
                    ref = FrameRef(frame_id, child_session, context_id, identity[0],
                                   identity[1], chain)
                    result.append(FrameSnapshot(ref, page))
                    pending.append((frame_id, child_session, chain))
                except (FrameGone, KeyError, RuntimeError):
                    self.omitted_frames += 1
                    continue
        return result

    def _owner(self, parent_session, backend_id, frame_id, *, resolve=False):
        try:
            node = self._send(parent_session, "DOM.describeNode",
                              backendNodeId=backend_id)["node"]
            if node.get("frameId") != frame_id or node.get("nodeName", "").upper() not in {"IFRAME", "FRAME"}:
                raise FrameGone("Iframe owner was replaced")
            if resolve:
                return self._send(parent_session, "DOM.resolveNode",
                                  backendNodeId=backend_id)["object"]["objectId"]
        except (KeyError, RuntimeError) as error:
            raise FrameGone("Iframe owner detached") from error

    def fresh(self, ref):
        """Check frame document epoch, URL, and every ancestor owner before mutation."""
        try:
            current = self._eval(ref.session, ref.context_id,
                                 "[performance.timeOrigin,location.href]")
            if current != [ref.epoch, ref.url]:
                return False
            for index, (_, parent_session, backend_id) in enumerate(ref.owners):
                next_id = ref.owners[index + 1][0] if index + 1 < len(ref.owners) else ref.frame_id
                self._owner(parent_session, backend_id, next_id)
            return True
        except (FrameGone, RuntimeError):
            return False

    def _point_in_session(self, ref, x, y):
        """Map a child viewport point into the top page's CSS input viewport.

        DOM.getBoxModel is already top-relative for same-process descendants, so
        composing its quads double-counts offsets. Read each owner's parent-local
        content box instead. Axis-aligned scaling is supported; rotation/skew is
        rejected rather than clicking a guessed point.
        """
        point = {"x": x, "y": y}
        for index in range(len(ref.owners) - 1, -1, -1):
            _, parent_session, backend_id = ref.owners[index]
            child_id = ref.frame_id if index == len(ref.owners) - 1 else ref.owners[index + 1][0]
            obj = self._owner(parent_session, backend_id, child_id, resolve=True)
            try:
                geometry = self._send(parent_session, "Runtime.callFunctionOn", objectId=obj,
                                     functionDeclaration="""function(){
  for(let e=this;e;e=e.parentElement || e.getRootNode().host) {
    const transform=getComputedStyle(e).transform;
    if(transform!=='none') {
      const m=new DOMMatrix(transform);
      if(!m.is2D || Math.abs(m.b)>1e-8 || Math.abs(m.c)>1e-8 || m.a<=0 || m.d<=0) return null;
    }
  }
  const r=this.getBoundingClientRect(),s=getComputedStyle(this),p=k=>parseFloat(s[k])||0;
  const sx=r.width/this.offsetWidth,sy=r.height/this.offsetHeight;
  return {w:this.clientWidth-p('paddingLeft')-p('paddingRight'),
          h:this.clientHeight-p('paddingTop')-p('paddingBottom'),
          x:r.left+(this.clientLeft+p('paddingLeft'))*sx,
          y:r.top+(this.clientTop+p('paddingTop'))*sy,sx,sy};
}""", returnByValue=True).get("result", {}).get("value")
                if not geometry:
                    raise FrameGone("Rotated or skewed frame owners are unsupported")
                w, h = geometry["w"], geometry["h"]
                if w <= 0 or h <= 0 or point["x"] < 0 or point["y"] < 0 or point["x"] >= w or point["y"] >= h:
                    raise FrameGone("Frame point lies outside its owner")
                translated = {"x": geometry["x"]+point["x"]*geometry["sx"],
                              "y": geometry["y"]+point["y"]*geometry["sy"]}
                check = self._send(parent_session, "Runtime.callFunctionOn", objectId=obj,
                                   functionDeclaration=_OWNER_POINT,
                                   arguments=[{"value": translated}], returnByValue=True)
                if check.get("exceptionDetails") or check.get("result", {}).get("value") is not True:
                    raise FrameGone("Frame point is covered or outside its owner")
            finally:
                self._send(parent_session, "Runtime.releaseObject", objectId=obj)
            point = translated
        return point

    def check_point(self, ref, x, y):
        """Validate all iframe owners and map a child viewport point to input space."""
        if not self.fresh(ref):
            raise FrameGone("Frame changed since observation")
        return self._point_in_session(ref, x, y)

    def check_target(self, ref, node):
        """Check an observed control's frame boundaries before script-driven input.

        Native SELECT changes do not dispatch an Input event; call this before
        browser_operation's SELECT branch so a covered/replaced iframe cannot
        receive a synthetic change event after observation.
        """
        if type(node) is not int or not self.fresh(ref):
            raise FrameGone("Frame or observed target changed")
        point = self._eval(ref.session, ref.context_id,
                           f"(() => {{ const c=window.__jevFast, e=c?.nodes.get({node});"
                           " return e?.isConnected ? c.point(e,12) : null; })()")
        if not point:
            raise FrameGone("Observed target is no longer hit-testable")
        return self.check_point(ref, point["x"], point["y"])

    def call_for(self, ref):
        """Make a `browser_operation(request={'call': ...})`-compatible CDP caller.

        Rechecks ownership and epoch before each input event. Ordinary Runtime
        operations remain in the frame's world, keeping node IDs scoped correctly.
        Parent should check normal snapshot page_key/guard first, just like top-level.
        """
        def bound(method, **params):
            if method == "Runtime.evaluate":
                params["contextId"] = ref.context_id
            if method.startswith("Input."):
                if not self.fresh(ref):
                    raise FrameGone("Frame changed since observation")
                if method == "Input.dispatchMouseEvent":
                    params.update(self._point_in_session(ref, params["x"], params["y"]))
                return self._send(self.session, method, **params)
            return self._send(ref.session, method, **params)
        return bound

    def close(self):
        """Detach only OOPIF sessions created by this helper, not the parent tab."""
        if self._remote is not None:
            for child in self._attached.values():
                self._remote.detach(child)
        self._attached.clear()
        # The route borrows the backend's browser connection; nothing else to close.
        self._remote = None
