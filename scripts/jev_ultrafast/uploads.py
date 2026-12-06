"""Upload only caller-authorized files to an observed HTML file input.

The model chooses an offered upload action (observed input node + allowed-file index),
not a path or a DOM selector. A single CDP mutation sets the file on that node; the
browser's native file picker is never opened.
"""

import json
import mimetypes
import os
import stat
from pathlib import Path


class AuthorizedUploads:
    """Resolve and retain an ordered allowlist supplied by the caller, never by the model.

    ``files`` is an iterable of local paths. Relative paths are resolved from the
    caller's current working directory at construction, not from a web document.
    ``self.files`` exposes the canonical paths in the same order so the snapshot
    can enumerate upload actions with ``file_index`` and a basename-only label.
    """

    def __init__(self, files):
        if isinstance(files, (str, bytes, os.PathLike)):
            raise TypeError("allowed files must be an iterable of paths, not a single path")
        resolved = []
        identities = []
        for file in files:
            if not isinstance(file, (str, os.PathLike)) or not os.fspath(file):
                raise ValueError("each allowed file must be a nonempty local path")
            path = Path(file).resolve(strict=True)
            info = path.stat()
            if not stat.S_ISREG(info.st_mode):
                raise ValueError(f"allowed upload is not a regular file: {path}")
            resolved.append(str(path))
            identities.append((info.st_dev, info.st_ino))
        self.files = tuple(resolved)
        self._identities = tuple(identities)
        self.names = tuple(Path(path).name for path in self.files)
        self.types = tuple(mimetypes.guess_type(path)[0] or "" for path in self.files)
        self._attempted = {}

    def upload(self, call, action, page):
        """Set allowed files on an observed input in one attempt, with no retry after mutation.

        ``call(method, **params)`` is the active frame's CDP transport. The snapshot
        must offer ``kind='upload'``, ``node``, ``id`` and ``file_index`` (zero-based), or
        ``file_index='all'`` with ``file_indices`` for an input observed with ``multiple``,
        and supply ``page_key``/``guards`` for the observed document. For a child
        frame, pass a call wrapper that applies its observed execution context to
        ``Runtime.evaluate``; the returned objectId identifies the actual node for
        ``DOM.setFileInputFiles`` in that frame. The upload is not a click.
        """
        from .browser import StalePage

        if not isinstance(action, dict) or action.get("kind") != "upload" or action not in page.get("actions", ()):
            raise StalePage("Upload action was not offered by this observation")
        node, index = action.get("node"), action.get("file_index")
        indices = action.get("file_indices") if index == "all" else [index]
        if (type(node) is not int or not isinstance(indices, list) or not indices or
                len(set(indices)) != len(indices) or
                any(type(i) is not int or not 0 <= i < len(self.files) for i in indices)):
            raise StalePage("Invalid observed upload node or allowed-file index")
        if not isinstance(action.get("id"), str):
            raise StalePage("Invalid observed upload action")
        guards = page.get("guards", {})
        guard = guards.get(str(node))
        if guard is None or "page_key" not in page:
            raise StalePage("Upload input has no observed guard")
        paths = [self.files[i] for i in indices]
        for i in indices:
            info = Path(self.files[i]).stat()
            if not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) != self._identities[i]:
                raise ValueError("Allowed upload file changed since authorization")

        # Perform the page-key, node-identity, meaning and input-type checks in one
        # read-only evaluation. Returning the element as a remote object binds the
        # subsequent CDP call to precisely this node, not a selector re-evaluation.
        expected = json.dumps({"key": page["page_key"], "guard": guard}, ensure_ascii=False)
        expression = """(() => {
          const c = window.__jevFast, e = c?.nodes.get(NODE);
          if (!e?.isConnected || e.tagName !== 'INPUT' || e.type !== 'file' ||
              c.blocked(e) ||
              JSON.stringify({key:c.pageKey(),guard:c.guard(e)}) !== JSON.stringify(EXPECTED))
            return null;
          return e;
        })()""".replace("NODE", str(node)).replace("EXPECTED", expected)
        result = call("Runtime.evaluate", expression=expression)
        if result.get("exceptionDetails"):
            raise StalePage("Document changed during upload validation")
        remote = result.get("result", {})
        object_id = remote.get("objectId")
        if not object_id:
            raise StalePage("Observed file input changed or became unavailable")
        attributes = call("Runtime.callFunctionOn", objectId=object_id,
                          functionDeclaration="function(){return [this.accept,this.multiple]}", returnByValue=True)
        value = attributes.get("result", {}).get("value")
        if attributes.get("exceptionDetails") or not isinstance(value, list) or not isinstance(value[0], str):
            raise StalePage("Upload input attributes could not be read")
        accept, multiple = value
        if len(paths) > 1 and multiple is not True:
            raise StalePage("Upload input no longer accepts multiple files")
        rules = [rule.strip().lower() for rule in accept.split(",") if rule.strip()]
        for i in indices:
            name, mime = self.names[i].lower(), self.types[i].lower()
            if rules and not any(
                (rule.startswith(".") and name.endswith(rule)) or rule == mime or
                (rule.endswith("/*") and mime.startswith(rule[:-1]))
                for rule in rules
            ):
                raise ValueError("Allowed upload file does not match this input's accept types")

        # Retain the observed page object so its identity cannot be recycled.
        # A failed CDP response may still mean the mutation happened.
        attempt = (id(page), action["id"])
        if attempt in self._attempted:
            raise RuntimeError("Upload already attempted for this observation; observe again")
        self._attempted[attempt] = page

        # Exactly one mutation attempt. On any CDP error, do not retry: the file may
        # already have been set and the page may already have processed its events.
        call("DOM.setFileInputFiles", files=paths, objectId=object_id)
        return {"executed": action["id"]}
