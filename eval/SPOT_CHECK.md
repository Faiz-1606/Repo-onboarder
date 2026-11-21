# Gold-set spot check

> **Verified 2026-11-21: all 15 labels confirmed correct by the repository
> owner.** No corrections were needed. See `LABEL_CHANGES.md`.

15 of 56 questions, stratified by type, seeded with `20261120` so the sample is reproducible. Regenerate with `python eval/generate_spot_check.py`.

For each one: does the cited location actually answer the question? Tick the box if yes. If no, say what is wrong - that is a label error and belongs in `LABEL_CHANGES.md`.

Sampled: 3 commit, 4 identifier, 5 nl, 3 unanswerable

---

## 1. `a-cm-03`  ·  fastapi  ·  commit  ·  dev

**Question:** Why did cleanup of yield-based dependencies change when a request is cancelled?

**Gold commits:**

- `5f4f9c197654`  (2026-11-13)  🐛 Fix async yield dependency cleanup on cancellation (#16739)

**Evidence:** This commit fixes async yield dependency cleanup on cancellation, the exact behaviour asked about.

- [ ] correct

---

## 2. `a-id-03`  ·  fastapi  ·  identifier  ·  dev

**Question:** Explain ensure_multipart_is_installed.

**Gold:** `fastapi/dependencies/utils.py:119-145`

```python
def ensure_multipart_is_installed() -> None:
    try:
        from python_multipart import __version__

        # Import an attribute that can be mocked/deleted in testing
        assert __version__ > "0.0.12"
    except (ImportError, AssertionError):
        try:
            # __version__ is available in both multiparts, and can be mocked
            from multipart import (  # type: ignore[no-redef,import-untyped]
                __version__,
            )

            assert __version__
            try:
                # parse_options_header is only available in the right multipart
                from multipart.multipart import (  # type: ignore[import-untyped]
                    parse_options_header,
                )

                assert parse_options_header
            except ImportError:
                logger.error(multipart_incorrect_install_error)
                raise RuntimeError(multipart_incorrect_install_error) from None
        except ImportError:
# ... 2 more lines (span is 119-145)
```

**Evidence:** This function imports the multipart parser and raises a runtime error naming the install problem when it is absent or the wrong package.

- [ ] correct

---

## 3. `a-id-04`  ·  fastapi  ·  identifier  ·  holdout

**Question:** What does generate_unique_id produce?

**Gold:** `fastapi/utils.py:95-100`

```python
def generate_unique_id(route: "APIRoute") -> str:
    operation_id = f"{route.name}{route.path_format}"
    operation_id = re.sub(r"\W", "_", operation_id)
    assert route.methods
    operation_id = f"{operation_id}_{list(route.methods)[0].lower()}"
    return operation_id
```

**Evidence:** It builds an operation id from the route name and path, replacing non-word characters and appending the first method.

- [ ] correct

---

## 4. `a-un-02`  ·  fastapi  ·  unanswerable  ·  dev

**Question:** How do I enable the bundled server-rendered admin interface?

**Gold:** deliberately empty - the repository has no such feature.

**Claim to check:** FastAPI has no bundled admin interface.

- [ ] correct (the repo really does not have this)

---

## 5. `f-cm-01`  ·  flask  ·  commit  ·  dev

**Question:** Why was the splitting of bracketed network addresses corrected?

**Gold commits:**

- `7203feabf723`  (2026-07-14)  Fix IPv6 server name parsing
- `de8429ffda8c`  (2026-07-14)  Fix IPv6 session transactions
- `05e9c6bd630e`  (2026-08-11)  Fix `.partition(":")` usage on potential IPv6 addresses (#6096)

**Evidence:** Three indexed commits cover this fix: the server-name parse, the session-transaction case, and the merge that titles it as the partition-on-colon bug.

- [ ] correct

---

## 6. `f-nl-04`  ·  flask  ·  nl  ·  dev

**Question:** How does a coroutine view get executed by a worker that only understands blocking calls?

**Gold:** `src/flask/app.py:1108-1120`

```python
    def ensure_sync(self, func: t.Callable[..., t.Any]) -> t.Callable[..., t.Any]:
        """Ensure that the function is synchronous for WSGI workers.
        Plain ``def`` functions are returned as-is. ``async def``
        functions are wrapped to run and wait for the response.

        Override this method to change how the app runs async views.

        .. versionadded:: 2.0
        """
        if iscoroutinefunction(func):
            return self.async_to_sync(func)

        return func
```

**Evidence:** This method detects a coroutine function and wraps it so it is driven to completion synchronously.

- [ ] correct

---

## 7. `f-nl-07`  ·  flask  ·  nl  ·  dev

**Question:** What controls whether sibling subdomains also receive the stored browser token?

**Gold:** `src/flask/sessions.py:175-185`

```python
    def get_cookie_domain(self, app: Flask) -> str | None:
        """The value of the ``Domain`` parameter on the session cookie. If not set,
        browsers will only send the cookie to the exact domain it was set from.
        Otherwise, they will send it to any subdomain of the given value as well.

        Uses the :data:`SESSION_COOKIE_DOMAIN` config.

        .. versionchanged:: 2.3
            Not set by default, does not fall back to ``SERVER_NAME``.
        """
        return app.config["SESSION_COOKIE_DOMAIN"]  # type: ignore[no-any-return]
```

**Evidence:** This property produces the Domain attribute, which is what widens a cookie from one exact name to its subdomains.

- [ ] correct

---

## 8. `f-un-04`  ·  flask  ·  unanswerable  ·  dev

**Question:** Why was the bundled WebSocket support removed?

**Gold:** deliberately empty - the repository has no such feature.

**Claim to check:** Flask never bundled WebSocket support, so no commit removed it.

- [ ] correct (the repo really does not have this)

---

## 9. `r-cm-03`  ·  requests  ·  commit  ·  dev

**Question:** Why were the digest authentication hash algorithms changed to declare they are not used for security?

**Gold commits:**

- `a044b020dea4`  (2026-04-15)  Move DigestAuth hash algorithms to use usedforsecurity=False (#7310)

**Evidence:** This commit moves the digest hashes to usedforsecurity=False, which is exactly what the question asks about.

- [ ] correct

---

## 10. `r-id-02`  ·  requests  ·  identifier  ·  dev

**Question:** Where is CaseInsensitiveDict implemented?

**Gold:** `src/requests/structures.py:20-93`

```python
class CaseInsensitiveDict(MutableMapping[str, _VT], Generic[_VT]):
    """A case-insensitive ``dict``-like object.

    Implements all methods and operations of
    ``MutableMapping`` as well as dict's ``copy``. Also
    provides ``lower_items``.

    All keys are expected to be strings. The structure remembers the
    case of the last key to be set, and ``iter(instance)``,
    ``keys()``, ``items()``, ``iterkeys()``, and ``iteritems()``
    will contain case-sensitive keys. However, querying and contains
    testing is case insensitive::

        cid = CaseInsensitiveDict()
        cid['Accept'] = 'application/json'
        cid['aCCEPT'] == 'application/json'  # True
        list(cid) == ['Accept']  # True

    For example, ``headers['content-encoding']`` will return the
    value of a ``'Content-Encoding'`` response header, regardless
    of how the header name was originally stored.

    If the constructor, ``.update``, or equality comparison
    operations are given keys that have equal ``.lower()``s, the
    behavior is undefined.
# ... 49 more lines (span is 20-93)
```

**Evidence:** The CaseInsensitiveDict class is defined here, including the lower_items helper its docstring advertises.

- [ ] correct

---

## 11. `r-id-05`  ·  requests  ·  identifier  ·  dev

**Question:** Find the cert_verify method on the HTTP adapter.

**Gold:** `src/requests/adapters.py:307-363`

```python
    def cert_verify(
        self, conn: Any, url: str, verify: _t.VerifyType, cert: _t.CertType
    ) -> None:
        """Verify a SSL certificate. This method should not be called from user
        code, and is only exposed for use when subclassing the
        :class:`HTTPAdapter <requests.adapters.HTTPAdapter>`.

        :param conn: The urllib3 connection object associated with the cert.
        :param url: The requested URL.
        :param verify: Either a boolean, in which case it controls whether we verify
            the server's TLS certificate, or a string, in which case it must be a path
            to a CA bundle to use
        :param cert: The SSL certificate to verify.
        """
        if url.lower().startswith("https") and verify:
            cert_loc = None

            # Allow self-specified cert location.
            if verify is not True:
                cert_loc = verify

            if not cert_loc:
                cert_loc = DEFAULT_CA_BUNDLE_PATH

            if not cert_loc or not os.path.exists(cert_loc):
# ... 32 more lines (span is 307-363)
```

**Evidence:** cert_verify is defined on HTTPAdapter here and resolves the CA bundle and client certificate paths for the connection.

- [ ] correct

---

## 12. `r-nl-02`  ·  requests  ·  nl  ·  dev

**Question:** If a server sends the client onward to a different machine, what keeps the original credentials from going along too?

**Gold:** `src/requests/sessions.py:154-184`

```python
    def should_strip_auth(self, old_url: str, new_url: str) -> bool:
        """Decide whether Authorization header should be removed when redirecting"""
        old_parsed = urlparse(old_url)
        new_parsed = urlparse(new_url)
        if old_parsed.hostname != new_parsed.hostname:
            return True
        # Special case: allow http -> https redirect when using the standard
        # ports. This isn't specified by RFC 7235, but is kept to avoid
        # breaking backwards compatibility with older versions of requests
        # that allowed any redirects on the same host.
        if (
            old_parsed.scheme == "http"
            and old_parsed.port in (80, None)
            and new_parsed.scheme == "https"
            and new_parsed.port in (443, None)
        ):
            return False

        # Handle default port usage corresponding to scheme.
        changed_port = old_parsed.port != new_parsed.port
        changed_scheme = old_parsed.scheme != new_parsed.scheme
        default_port = (DEFAULT_PORTS.get(old_parsed.scheme, None), None)
        if (
            not changed_scheme
            and old_parsed.port in default_port
# ... 6 more lines (span is 154-184)
```

**Evidence:** This method returns true when the scheme, host or port of the new target differs, which is what causes the header carrying credentials to be dropped.

- [ ] correct

---

## 13. `r-nl-04`  ·  requests  ·  nl  ·  holdout

**Question:** How does the client work out how to decode a reply when the server never says?

**Gold:** `src/requests/models.py:896-904`

```python
    @property
    def apparent_encoding(self) -> str | None:
        """The apparent encoding, provided by the charset_normalizer or chardet libraries."""
        if chardet is not None:
            return chardet.detect(self.content)["encoding"]
        else:
            # If no character detection library is available, we'll fall back
            # to a standard Python utf-8 str.
            return "utf-8"
```

**Evidence:** This property delegates to whichever detection library is installed and falls back to utf-8 when none is.

- [ ] correct

---

## 14. `r-nl-06`  ·  requests  ·  nl  ·  holdout

**Question:** How does the client decide to skip a configured intermediary for one particular destination?

**Gold:** `src/requests/utils.py:810-870`

```python
def should_bypass_proxies(url: str, no_proxy: str | None) -> bool:
    """
    Returns whether we should bypass proxies or not.

    :rtype: bool
    """

    # Prioritize lowercase environment variables over uppercase
    # to keep a consistent behaviour with other http projects (curl, wget).
    def get_proxy(key: str) -> str | None:
        return os.environ.get(key) or os.environ.get(key.upper())

    # First check whether no_proxy is defined. If it is, check that the URL
    # we're getting isn't in the no_proxy list.
    no_proxy_arg = no_proxy
    if no_proxy is None:
        no_proxy = get_proxy("no_proxy")
    parsed = urlparse(url)
    hostname = parsed.hostname

    if hostname is None:
        # URLs don't always have hostnames, e.g. file:/// urls.
        return True

    if no_proxy:
# ... 36 more lines (span is 810-870)
```

**Evidence:** This function evaluates the bypass list, including network-range and exact-name matching, to decide whether to go direct.

- [ ] correct

---

## 15. `r-un-04`  ·  requests  ·  unanswerable  ·  dev

**Question:** Why was the built-in response caching layer removed?

**Gold:** deliberately empty - the repository has no such feature.

**Claim to check:** requests never had a built-in response cache, so no commit removed one.

- [ ] correct (the repo really does not have this)

---
