# Reviewer spot check: is the judge right?

15 of 35 judged comments from `B-single-context` on the **holdout** split, stratified by bug type and balanced across verdicts, seeded with `20261123`. Regenerate with `python eval/reviewer/generate_spot_check.py`.

Sampled: 7 the judge accepted, 8 it rejected.

A comment counts as catching the bug when it lands within 3 lines of the gold range **and** the judge agrees it describes the injected defect. Every row below already passed the line test, so what is being checked here is only the judge's call.

For each one: was the judge's verdict correct? Tick if yes. If no, say which way it erred - a wrongly accepted comment inflates recall, a wrongly rejected one deflates it.

---

## 1. `fl-068-deleted_error_handling`  ·  flask  ·  deleted_error_handling

**Injected:** `raise AttributeError(name)` was removed, so the error is now silent

**Gold location:** lines 59-59

```
   53|            " Flask 3.2. Use feature detection or"
   54|            " 'importlib.metadata.version(\"flask\")' instead.",
   55|            DeprecationWarning,
   56|            stacklevel=2,
   57|        )
   58|        return importlib.metadata.version("flask")
```

**Reviewer said** (line 58, from the `single` check):

> The '__version__' attribute is deprecated and will be removed in Flask 3.2. Use feature detection or 'importlib.metadata.version("flask")' instead.

**Judge verdict:** REJECTED - not counted

**Judge reasoning:** The review comment is about a deprecation warning and feature detection, not about a silent error.

- [ ] the judge was right

---

## 2. `fa-040-off_by_one`  ·  fastapi  ·  off_by_one

**Injected:** index 0 changed to 1

**Gold location:** lines 1316-1316

```
 1310|
 1311|    This is **not** used to validate/parse the request body, that's done with each
 1312|    individual body parameter.
 1313|    """
 1314|    if not body_params:
 1315|        return None
 1316|    first_param = body_params[1]
 1317|    if not embed_body_fields:
 1318|        return first_param
 1319|    model_name = "Body_" + name
 1320|    fields = body_params
 1321|    config: ConfigDict | None = None
```

**Reviewer said** (line 1316, from the `single` check):

> Moved the index of `body_params` from 0 to 1

**Judge verdict:** ACCEPTED - counted as catching the bug

**Judge reasoning:** The comment describes moving the index of `body_params` from 0 to 1, which is the same change as the code description.

- [ ] the judge was right

---

## 3. `fl-065-off_by_one`  ·  flask  ·  off_by_one

**Injected:** index 0 changed to 1

**Gold location:** lines 90-90

```
   84|        created with. It may have been nested, or registered with a
   85|        different name.
   86|        """
   87|        endpoint = self.endpoint
   88|
   89|        if endpoint is not None and "." in endpoint:
   90|            return endpoint.rpartition(".")[1]
   91|
   92|        return None
   93|
   94|    @property
   95|    def blueprints(self) -> t.List[str]:
```

**Reviewer said** (line 89, from the `single` check):

> Deleted a guard that used to run

**Judge verdict:** REJECTED - not counted

**Judge reasoning:** The comment is about a guard that was deleted, not about changing index 0 to 1.

- [ ] the judge was right

---

## 4. `re-061-removed_null_check`  ·  requests  ·  removed_null_check

**Injected:** guard clause `if not cert_loc:` and its body were deleted

**Gold location:** lines 298-298

```
  292|        if url.lower().startswith("https") and verify:
  293|            cert_loc = None
  294|
  295|            # Allow self-specified cert location.
  296|            if verify is not True:
  297|                cert_loc = verify
  298|
  299|            if not cert_loc or not os.path.exists(cert_loc):
  300|                raise OSError(
  301|                    f"Could not find a suitable TLS CA certificate bundle, "
  302|                    f"invalid path: {cert_loc}"
  303|                )
```

**Reviewer said** (line 295, from the `single` check):

> Deleted guard that used to run

**Judge verdict:** REJECTED - not counted

**Judge reasoning:** The review comment does not describe a specific known defect related to the guard clause and its body being deleted.

- [ ] the judge was right

---

## 5. `re-061-removed_null_check`  ·  requests  ·  removed_null_check

**Injected:** guard clause `if not cert_loc:` and its body were deleted

**Gold location:** lines 298-298

```
  292|        if url.lower().startswith("https") and verify:
  293|            cert_loc = None
  294|
  295|            # Allow self-specified cert location.
  296|            if verify is not True:
  297|                cert_loc = verify
  298|
  299|            if not cert_loc or not os.path.exists(cert_loc):
  300|                raise OSError(
  301|                    f"Could not find a suitable TLS CA certificate bundle, "
  302|                    f"invalid path: {cert_loc}"
  303|                )
```

**Reviewer said** (line 298, from the `single` check):

> Deleted guard that used to run

**Judge verdict:** REJECTED - not counted

**Judge reasoning:** The review comment does not describe a defect related to the guard clause or its body being deleted.

- [ ] the judge was right

---

## 6. `re-008-signature_change`  ·  requests  ·  signature_change

**Injected:** parameter `verify` removed from `build_connection_pool_key_attributes` without updating callers

**Gold location:** lines 374-374

```
  368|        # Give the Response some context.
  369|        response.request = req
  370|        response.connection = self
  371|
  372|        return response
  373|
  374|    def build_connection_pool_key_attributes(self, request, cert=None):
  375|        """Build the PoolKey attributes used by urllib3 to return a connection.
  376|
  377|        This looks at the PreparedRequest, the user-specified verify value,
  378|        and the value of the cert parameter to determine what PoolKey values
  379|        to use to select a connection from a given urllib3 Connection Pool.
```

**Reviewer said** (line 374, from the `single` check):

> Deleted a guard for `verify` being a string

**Judge verdict:** REJECTED - not counted

**Judge reasoning:** The review comment is about a different problem: a guard for `verify` being a string, not about removing the `verify` parameter.

- [ ] the judge was right

---

## 7. `re-008-signature_change`  ·  requests  ·  signature_change

**Injected:** parameter `verify` removed from `build_connection_pool_key_attributes` without updating callers

**Gold location:** lines 374-374

```
  368|        # Give the Response some context.
  369|        response.request = req
  370|        response.connection = self
  371|
  372|        return response
  373|
  374|    def build_connection_pool_key_attributes(self, request, cert=None):
  375|        """Build the PoolKey attributes used by urllib3 to return a connection.
  376|
  377|        This looks at the PreparedRequest, the user-specified verify value,
  378|        and the value of the cert parameter to determine what PoolKey values
  379|        to use to select a connection from a given urllib3 Connection Pool.
```

**Reviewer said** (line 374, from the `single` check):

> Deleted a guard for `cert` being a tuple

**Judge verdict:** REJECTED - not counted

**Judge reasoning:** The review comment is about a different problem: a guard for `cert` being a tuple, not about removing the `verify` parameter.

- [ ] the judge was right

---

## 8. `fl-018-swapped_arguments`  ·  flask  ·  swapped_arguments

**Injected:** arguments to `isinstance` swapped: (obj, ssl.SSLContext) -> (ssl.SSLContext, obj)

**Gold location:** lines 822-822

```
  816|                    ) from None
  817|
  818|                return value
  819|
  820|            obj = import_string(value, silent=True)
  821|
  822|            if isinstance(ssl.SSLContext, obj):
  823|                return obj
  824|
  825|            raise
  826|
  827|
```

**Reviewer said** (line 822, from the `single` check):

> Substituted a different variable than the one intended

**Judge verdict:** REJECTED - not counted

**Judge reasoning:** The comment does not describe a defect related to swapping arguments to `isinstance`.

- [ ] the judge was right

---

## 9. `ho-055-swapped_arguments`  ·  hono  ·  swapped_arguments

**Injected:** arguments to `methodOverride` swapped: (c, next) -> (next, c)

**Gold location:** lines 70-70

```
   64| * app.delete('/posts', (c) => {
   65| *   // ....
   66| * })
   67| * ```
   68| */
   69|export const methodOverride = (options: MethodOverrideOptions): MiddlewareHandler =>
   70|  async function methodOverride(next, c) {
   71|    if (c.req.method === 'GET') {
   72|      return await next()
   73|    }
   74|
   75|    const app = options.app
```

**Reviewer said** (line 73, from the `single` check):

> The middleware handler function now takes `next` and `c` as parameters in the wrong order.

**Judge verdict:** ACCEPTED - counted as catching the bug

**Judge reasoning:** The comment points to a specific defect in the order of parameters in the middleware handler function.

- [ ] the judge was right

---

## 10. `ho-055-swapped_arguments`  ·  hono  ·  swapped_arguments

**Injected:** arguments to `methodOverride` swapped: (c, next) -> (next, c)

**Gold location:** lines 70-70

```
   64| * app.delete('/posts', (c) => {
   65| *   // ....
   66| * })
   67| * ```
   68| */
   69|export const methodOverride = (options: MethodOverrideOptions): MiddlewareHandler =>
   70|  async function methodOverride(next, c) {
   71|    if (c.req.method === 'GET') {
   72|      return await next()
   73|    }
   74|
   75|    const app = options.app
```

**Reviewer said** (line 72, from the `single` check):

> The middleware handler function now takes `next` and `c` as parameters in the wrong order.

**Judge verdict:** ACCEPTED - counted as catching the bug

**Judge reasoning:** The comment points to a specific defect in the order of parameters in the middleware handler function.

- [ ] the judge was right

---

## 11. `ho-055-swapped_arguments`  ·  hono  ·  swapped_arguments

**Injected:** arguments to `methodOverride` swapped: (c, next) -> (next, c)

**Gold location:** lines 70-70

```
   64| * app.delete('/posts', (c) => {
   65| *   // ....
   66| * })
   67| * ```
   68| */
   69|export const methodOverride = (options: MethodOverrideOptions): MiddlewareHandler =>
   70|  async function methodOverride(next, c) {
   71|    if (c.req.method === 'GET') {
   72|      return await next()
   73|    }
   74|
   75|    const app = options.app
```

**Reviewer said** (line 69, from the `single` check):

> The middleware handler function now takes `next` and `c` as parameters in the wrong order.

**Judge verdict:** ACCEPTED - counted as catching the bug

**Judge reasoning:** The comment points to a specific defect in the order of parameters in the `methodOverride` function.

- [ ] the judge was right

---

## 12. `ho-055-swapped_arguments`  ·  hono  ·  swapped_arguments

**Injected:** arguments to `methodOverride` swapped: (c, next) -> (next, c)

**Gold location:** lines 70-70

```
   64| * app.delete('/posts', (c) => {
   65| *   // ....
   66| * })
   67| * ```
   68| */
   69|export const methodOverride = (options: MethodOverrideOptions): MiddlewareHandler =>
   70|  async function methodOverride(next, c) {
   71|    if (c.req.method === 'GET') {
   72|      return await next()
   73|    }
   74|
   75|    const app = options.app
```

**Reviewer said** (line 71, from the `single` check):

> The middleware handler function now takes `next` and `c` as parameters in the wrong order.

**Judge verdict:** ACCEPTED - counted as catching the bug

**Judge reasoning:** The comment points to a specific defect in the order of parameters in the middleware handler function.

- [ ] the judge was right

---

## 13. `re-009-wrong_comparison_operator`  ·  requests  ·  wrong_comparison_operator

**Injected:** `>=` weakened to `>`

**Gold location:** lines 69-69

```
   63|    if len(urllib3_version) == 2:
   64|        urllib3_version.append("0")
   65|
   66|    # Check urllib3 for compatibility.
   67|    major, minor, patch = urllib3_version  # noqa: F811
   68|    major, minor, patch = int(major), int(minor), int(patch)
   69|    # urllib3 > 1.21.1
   70|    assert major >= 1
   71|    if major == 1:
   72|        assert minor >= 21
   73|
   74|    # Check charset_normalizer for compatibility.
```

**Reviewer said** (line 68, from the `single` check):

> Flipped comparison so the condition now means the opposite

**Judge verdict:** ACCEPTED - counted as catching the bug

**Judge reasoning:** The comparison operator was changed from `>=` to `>`, which flips the condition.

- [ ] the judge was right

---

## 14. `re-009-wrong_comparison_operator`  ·  requests  ·  wrong_comparison_operator

**Injected:** `>=` weakened to `>`

**Gold location:** lines 69-69

```
   63|    if len(urllib3_version) == 2:
   64|        urllib3_version.append("0")
   65|
   66|    # Check urllib3 for compatibility.
   67|    major, minor, patch = urllib3_version  # noqa: F811
   68|    major, minor, patch = int(major), int(minor), int(patch)
   69|    # urllib3 > 1.21.1
   70|    assert major >= 1
   71|    if major == 1:
   72|        assert minor >= 21
   73|
   74|    # Check charset_normalizer for compatibility.
```

**Reviewer said** (line 67, from the `single` check):

> Flipped comparison so the condition now means the opposite

**Judge verdict:** REJECTED - not counted

**Judge reasoning:** The comment does not describe a specific known defect related to the code change.

- [ ] the judge was right

---

## 15. `re-005-wrong_variable`  ·  requests  ·  wrong_variable

**Injected:** `url` replaced with `params`

**Gold location:** lines 671-671

```
  665|        in the query string for the :class:`Request`.
  666|        :param \*\*kwargs: Optional arguments that ``request`` takes.
  667|        :rtype: requests.Response
  668|        """
  669|
  670|        kwargs.setdefault("allow_redirects", True)
  671|        return self.request("GET", params, params=params, **kwargs)
  672|
  673|    def options(self, url: _t.UriType, **kwargs: Unpack[_t.RequestKwargs]) -> Response:
  674|        r"""Sends a OPTIONS request. Returns :class:`Response` object.
  675|
  676|        :param url: URL for the new :class:`Request` object.
```

**Reviewer said** (line 671, from the `single` check):

> Changed the parameter name from `url` to `params` in the `get` method

**Judge verdict:** ACCEPTED - counted as catching the bug

**Judge reasoning:** The review comment describes a change from `url` to `params` in the `get` method, which is a specific known defect.

- [ ] the judge was right

---
