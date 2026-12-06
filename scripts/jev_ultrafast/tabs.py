"""Opener-scoped popup discovery and explicit switching for both CDP backends.

Only the root tab and page targets whose opener chain leads to it are offered. The model
receives indices from ``observe``; a switch may name only an index from that observation,
never a target ID supplied by the model. A borrowed root and its popups remain open when
this manager closes. An owned root and all of its popup descendants are closed together.

DrissionPage discovery and target commands use its own ``call`` transport. Popup
wrappers borrow DrissionPage tab objects; no Browser Harness session is attached.
"""

from .browser import Browser, StalePage, cdp
from .drission import DrissionBrowser


class UnsupportedTabs(RuntimeError):
    """Popup discovery is unavailable for this browser transport."""


class TabManager:
    """Discover and attach to page targets opened by ``root_browser``.

    ``observe()`` returns records containing ``index``, ``title``, ``url``, ``active``,
    and ``opener_index``. The root has index 1 and no opener. Indices stay stable for
    this manager's lifetime and are never reused. ``switch(index)`` checks the most
    recent observed mapping against fresh CDP target information and returns a Browser
    for the selected tab; it does not activate a Chrome window or tab. The caller must
    invalidate its pending page decision and take a new DOM observation after switching.
    ``close()`` is idempotent; do not separately close the owned root browser.
    """

    def __init__(self, root_browser):
        if not isinstance(root_browser, Browser):
            raise TypeError("Expected a Browser or DrissionBrowser")
        self._drission = isinstance(root_browser, DrissionBrowser)
        self.root = root_browser
        self.owned = bool(root_browser.target)
        self.root_id = (root_browser.tab.tab_id if self._drission else
                        root_browser.target or self._session_target_id())
        if not self.root_id:
            raise UnsupportedTabs("Cannot identify the attached root tab")
        self.active = root_browser
        self._active_id = self.root_id
        self._indices = {self.root_id: 1}
        self._next_index = 2
        self._observed = {}
        self._sessions = {}  # target ID -> (manager-attached session ID, Browser wrapper)
        self._closed = False

    def _control(self, method, **params):
        """Use only the root backend for browser-level target commands."""
        return self.root.call(method, **params) if self._drission else cdp(method, **params)

    def _session_target_id(self):
        # Harness strips session IDs on Target.* calls; the top page's frame ID
        # identifies its page target without consulting the daemon's active tab.
        return self.root.call("Page.getFrameTree")["frameTree"]["frame"]["id"]

    def _related(self, *, allow_closed_root=False):
        """A current opener tree rooted at our tab; never list unrelated user tabs."""
        infos = {
            info["targetId"]: info
            for info in self._control("Target.getTargets").get("targetInfos", [])
            if info.get("type") == "page" and info.get("targetId")
        }
        if self.root_id not in infos:
            if not allow_closed_root:
                raise StalePage("Root browser tab is no longer open")
            infos[self.root_id] = {"targetId": self.root_id}
        related = {self.root_id: infos[self.root_id]}
        # Fixed-point walk handles targets returned before their opener in the CDP list.
        remaining = {target_id: info for target_id, info in infos.items() if target_id != self.root_id}
        while remaining:
            children = {target_id: info for target_id, info in remaining.items()
                        if info.get("openerId") in related}
            if not children:
                break
            related.update(children)
            for target_id in children:
                del remaining[target_id]
        return related

    def observe(self):
        """Safely list only the root and its live opener-descendant pages."""
        if self._closed:
            raise RuntimeError("Tab manager is closed")
        related = self._related()
        # Assign stable indices once; expose the tree in parent-before-child order.
        pending = set(related) - set(self._indices)
        while pending:
            ready = sorted(target_id for target_id in pending
                           if related[target_id].get("openerId") in self._indices)
            if not ready:
                raise StalePage("Popup opener disappeared during discovery")
            for target_id in ready:
                self._indices[target_id] = self._next_index
                self._next_index += 1
                pending.remove(target_id)
        self._observed = {self._indices[target_id]: (target_id, info.get("openerId"))
                          for target_id, info in related.items()}
        return [
            {
                "index": self._indices[target_id],
                "title": info.get("title", ""),
                "url": info.get("url", ""),
                "active": target_id == self._active_id,
                "opener_index": self._indices.get(info.get("openerId")),
            }
            for target_id, info in sorted(related.items(), key=lambda item: self._indices[item[0]])
        ]

    def observe_page(self, page):
        """Add code-owned tab actions to a fresh DOM observation."""
        from .browser import fingerprint

        tabs = self.observe()
        page["tabs"] = tabs
        page["actions"].extend(
            {"id": "switch_tab_"+str(tab["index"]), "kind": "switch_tab", "index": tab["index"],
             "label": "Switch to tab "+str(tab["index"])+": "+tab["title"][:80]+" "+tab["url"][:160]}
            for tab in tabs if not tab["active"]
        )
        page["fingerprint"] = fingerprint(page)
        return page

    def export_observation(self):
        """Copy code-owned tab identities for a pending decision across attachments.

        This is private application state, not a model payload. Only ``observe``'s
        numeric indices belong in the model request.
        """
        if self._closed:
            raise RuntimeError("Tab manager is closed")
        return {
            "root_id": self.root_id,
            "indices": dict(self._indices),
            "next_index": self._next_index,
            "active_index": self._indices[self._active_id],
            "observed": [[index, target_id, opener_id]
                         for index, (target_id, opener_id) in self._observed.items()],
        }

    def restore_observation(self, data):
        """Restore trusted pending-decision state for this exact root tab.

        Restoration grants no new target access: ``switch`` still checks a fresh
        opener tree before attaching. Never pass model output to this method.
        """
        if self._closed:
            raise RuntimeError("Tab manager is closed")
        if not isinstance(data, dict) or data.get("root_id") != self.root_id:
            raise StalePage("Pending tab observation belongs to another root tab")
        indices, observed = data.get("indices"), data.get("observed")
        next_index = data.get("next_index")
        if (not isinstance(indices, dict) or not isinstance(observed, list) or
                indices.get(self.root_id) != 1 or type(next_index) is not int or
                any(not isinstance(target, str) or not target or type(index) is not int or index < 1
                    for target, index in indices.items()) or
                len(set(indices.values())) != len(indices) or
                next_index <= max(indices.values()) or
                type(data.get("active_index")) is not int or
                data["active_index"] not in indices.values()):
            raise StalePage("Invalid pending tab observation")
        restored = {}
        for identity in observed:
            if not isinstance(identity, (tuple, list)) or len(identity) != 3:
                raise StalePage("Invalid pending tab identity")
            index, target_id, opener_id = identity
            if type(index) is not int or index in restored:
                raise StalePage("Invalid pending tab identity")
            if (not isinstance(target_id, str) or indices.get(target_id) != index or
                    (opener_id is not None and not isinstance(opener_id, str))):
                raise StalePage("Invalid pending tab identity")
            restored[index] = (target_id, opener_id)
        self._indices = dict(indices)
        self._next_index = next_index
        self._observed = restored

    def _browser_if_attached(self, target_id):
        if target_id == self.root_id:
            return self.root
        attached = self._sessions.get(target_id)
        return attached[1] if attached else None

    def switch(self, index):
        """Switch only to a previously observed, still opener-related target.

        Revalidate the target and its opener against current CDP discovery, then attach
        without activating Chrome's visible tab. A tab that closed or lost its opener
        cannot be switched to. No model-provided string becomes a CDP target ID.
        """
        if self._closed:
            raise RuntimeError("Tab manager is closed")
        if type(index) is not int or index not in self._observed:
            raise StalePage("Tab index was not offered in the latest observation")
        target_id, opener_id = self._observed[index]
        info = self._related().get(target_id)
        if info is None or info.get("openerId") != opener_id:
            raise StalePage("Observed popup is no longer related to this tab")
        browser = self._browser_if_attached(target_id)
        if browser is None:
            if self._drission:
                browser = DrissionBrowser.from_tab(self.root.tab.browser.get_tab(target_id))
                session = None  # DrissionPage, not this manager, owns the tab's CDP session.
            else:
                session = self._control("Target.attachToTarget", targetId=target_id, flatten=True)["sessionId"]
                try:
                    browser = Browser.from_session(session)
                except BaseException:
                    try:
                        self._control("Target.detachFromTarget", sessionId=session)
                    except Exception:
                        pass  # attachment may have disappeared along with the page
                    raise
            browser.uploads = self.root.uploads
            self._sessions[target_id] = (session, browser)
        self.active = browser
        self._active_id = target_id
        return browser

    def close(self):
        """Release only our sessions; close opener descendants only for an owned root."""
        if self._closed:
            return
        self._closed = True
        for session, browser in self._sessions.values():
            try:
                browser.close()  # release frame helper sessions before detaching this tab
                if not self._drission:
                    browser.call("Emulation.setFocusEmulationEnabled", enabled=False)
            except Exception:
                pass  # the page may already have closed
            try:
                if session is not None:
                    self._control("Target.detachFromTarget", sessionId=session)
            except Exception:
                pass  # a closed page detaches its session itself
        self._sessions.clear()
        if self.owned:
            try:
                descendants = self._related(allow_closed_root=True)
            except Exception:
                descendants = {}  # still try closing the root if discovery is unavailable
            for target_id in descendants:
                if target_id != self.root_id:
                    try:
                        self._control("Target.closeTarget", targetId=target_id)
                    except Exception:
                        pass  # already closed
            self.root.close()
