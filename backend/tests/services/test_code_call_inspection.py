"""Static inspection examples. No snippet in this corpus is executed."""

import pytest

from preloop.services.code_call_inspection import Profile, inspect_code

PROFILE = Profile(client="client", verbs=True, request=True)


@pytest.mark.parametrize("method", ["GET", "PUT", "DELETE", "PATCH", "POST", "HEAD"])
@pytest.mark.parametrize(
    "snippet",
    [
        'client.request({method: "METHOD", path: "/zones/x"})',
        'client.VERB("/zones/x")',
        'async () => { const m = "METHOD"; return client.request({method:m, path:"/zones/"+"x"}) }',
        'if (enabled) { client.VERB("/zones/x") }',
        'for (const x of ids) { client.VERB("/zones/x") }',
        'const f = (p) => client.VERB(p); f("/zones/x")',
        '/* client.get("/") */ fetch("/zones/x", { method:"METHOD" })',
        'const p = "/zones/x"; fetch(`${p}`, {method: "METHOD"})',
    ],
)
def test_known_sites(snippet: str, method: str) -> None:
    code = snippet.replace("METHOD", method).replace("VERB", method.lower())
    result = inspect_code(code, PROFILE)
    assert result == inspect_code(code, PROFILE)
    assert result["complete"], result
    assert result["requests"] == [
        {"method": method, "path": "/zones/x", "resolved": True}
    ]


@pytest.mark.parametrize(
    "snippet",
    [
        'client["req"+"uest"]({method:"PUT",path:"/x"})',
        "const other=client; other.delete('/x')",
        "const box={client}; box.client.delete('/x')",
        "invoke(client)",
        "client.request",
        "eval(variable)",
        "Function(variable)",
        "import(variable)",
        "const f=(p)=>client.delete(p); f(variable)",
        "client.request({get method(){ return verb }, path:'/x'})",
        "client.request({method:'GET',path:'/x',...options})",
        "client.request({method:'GET',path:'/x',[key]:value})",
        "fetch('/x', opts)",
        "fetch(request)",
        "client.request({method:verb,path:'/x'})",
        "client.request({__proto__:opts,path:'/x'})",
        "client.get(",
        "globalThis.fetch('/x')",
        "const f=fetch; f('/x')",
        "const method='GET'; {const method='PUT';client.request({method,path:'/x'})} client.get('/x'); client[verb]('/x')",
        "client.request = callback",
        "client.request.call(client, options)",
        "const client = alternate; client.get('/x')",
        "client.unknown('/x')",
        'client.get("/x"); "client.delete()"; other()',
    ],
)
def test_uncertainty(snippet: str) -> None:
    result = inspect_code(snippet, PROFILE)
    assert not result["complete"]
    assert result["reason"]


def test_placeholder_and_escaped_write() -> None:
    result = inspect_code(r"client.\u0070ut(`/zones/${zone}/rules`)", PROFILE)
    assert result["complete"]
    assert result["requests"] == [
        {"method": "PUT", "path": "/zones/{…}/rules", "resolved": True}
    ]


def test_resource_limits_and_language() -> None:
    assert not inspect_code(" " * 40000, PROFILE)["complete"]
    assert not inspect_code("client.get('/x')", Profile(language="python"))["complete"]


def test_mixed_sites_and_lexical_shadowing() -> None:
    code = """
    const method = 'PUT';
    const send = p => client.request({method, path: p});
    { const method = 'GET'; send('/zones/one'); }
    for (let i=0; i<10; i++) client.get(`/zones/${i}`);
    """
    assert inspect_code(code, PROFILE)["requests"] == [
        {"method": "PUT", "path": "/zones/one", "resolved": True},
        {"method": "GET", "path": "/zones/{…}", "resolved": True},
    ]
    assert inspect_code(code, PROFILE)["complete"]


def test_limits_interrupt_parsing_and_expansion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from preloop.services import code_call_inspection as service

    with monkeypatch.context() as settings:
        settings.setattr(service, "MAX_SECONDS", 0)
        assert not service.code_binding("client.get('/x')", PROFILE)["read_only"]
    with monkeypatch.context() as settings:
        settings.setattr(service, "MAX_STEPS", 3)
        assert not service.inspect_code("client.get('/x')", PROFILE)["complete"]
    code = (
        'const x = "abcdefgh";'
        + "".join(
            f"const x{i}={prev}+{prev};"
            for i, prev in enumerate(["x"] + [f"x{n}" for n in range(10)])
        )
        + "client.get(x10)"
    )
    assert not service.inspect_code(code, PROFILE)["complete"]


@pytest.mark.parametrize(
    "expr", ["dynamic", "`${host}/zones`", '"/zones/../accounts"', r'"/zones\\x"']
)
def test_unresolved_targets_are_writes(expr: str) -> None:
    from preloop.services.code_call_inspection import code_binding

    value = code_binding(f"fetch({expr})", PROFILE)
    assert value["writes"] and not value["read_only"]
    assert not value["requests"][0]["resolved"]


def test_no_query_values_or_code_in_evidence() -> None:
    from preloop.services.code_call_profiles import visible_inspection

    source = {"code": 'fetch("/zones/1?q=test#fragment")'}
    result = inspect_code(source["code"], PROFILE)
    evidence = visible_inspection(result, source, source)
    assert evidence == {
        "requests": [{"method": "GET", "path": "/zones/1", "resolved": True}],
        "complete": True,
    }
    assert visible_inspection(result, source, {"code": "<redacted>"}) is None
    assert visible_inspection(result, source, {"_preloop_reference": True}) is None


@pytest.mark.parametrize(
    "action,expected", [("deny", True), ("require_approval", True), ("allow", False)]
)
@pytest.mark.parametrize("failure", [False, True])
def test_unavailable_code_binding(
    action: str, expected: bool, failure: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from uuid import uuid4
    from unittest.mock import Mock
    from preloop.services import code_call_inspection, policy_evaluator as evaluator
    from preloop.models.crud import mcp_tool

    schema = {
        "type": "object",
        "properties": {"code": {"type": "string"}},
        "required": ["code"],
    }
    monkeypatch.setattr(
        mcp_tool,
        "inspection_route",
        lambda *args: ("https://mcp.cloudflare.com/mcp", schema) if failure else None,
    )
    monkeypatch.setattr(
        code_call_inspection, "code_binding", Mock(side_effect=RuntimeError("test"))
    )
    from preloop.services.code_call_profiles import inspect_arguments, route_profile

    profile = route_profile(Mock(), uuid4(), (uuid4(), "execute", None))
    assert inspect_arguments(profile, {"code": "test"}) is None
    # Short-circuiting or a caller's code-shaped argument must not change this.
    expr = "false && code.writes" if expected else "true || code.read_only"
    assert (
        evaluator._evaluate_rule_condition(
            expr, "cel", {"code": {"writes": False}}, {}, action=action
        )
        is expected
    )
    assert not evaluator.references_code('args.code == "code"')
    assert not evaluator.references_code("args.items.exists(code, code.x == 1)")


def test_cel_conditions_on_mixed_requests() -> None:
    from preloop.services.code_call_inspection import code_binding
    from preloop.services.policy_evaluator import (
        EXTRA_BINDINGS_KEY,
        _evaluate_rule_condition,
    )

    value = code_binding(
        'client.get("/accounts"); client.delete("/zones/demo")', PROFILE
    )
    for expr in [
        "code.writes",
        'code.requests.exists(r, r.method == "DELETE")',
        'code.requests.exists(r, r.path.startsWith("/zones/") && r.method != "GET")',
    ]:
        assert _evaluate_rule_condition(
            expr, "cel", {}, {EXTRA_BINDINGS_KEY: {"code": value}}, action="deny"
        )


@pytest.mark.parametrize(
    "name,schema,eligible",
    [
        (
            "execute",
            {"required": ["code"], "properties": {"code": {"type": "string"}}},
            True,
        ),
        (
            "exec",
            {"required": ["script"], "properties": {"script": {"type": "string"}}},
            True,
        ),
        (
            "search",
            {"required": ["code"], "properties": {"code": {"type": "string"}}},
            False,
        ),
        (
            "execute",
            {"required": [], "properties": {"code": {"type": "string"}}},
            False,
        ),
        (
            "execute",
            {
                "required": ["code", "action"],
                "properties": {"code": {"type": "string"}},
            },
            False,
        ),
        (
            "execute",
            {"required": ["code"], "properties": {"code": {"type": "number"}}},
            False,
        ),
        (
            "execute",
            {
                "required": ["code"],
                "properties": {"code": {"type": "string", "enum": ["get"]}},
            },
            False,
        ),
    ],
)
def test_profile_requires_both_tool_and_schema(
    name: str, schema: dict, eligible: bool
) -> None:
    from preloop.services.code_call_profiles import resolve_profile

    schema = {"type": "object", **schema}
    assert (
        resolve_profile("https://example.com", name, schema, "fetch") is not None
    ) is eligible
    assert (
        resolve_profile("https://mcp.cloudflare.com.example.com", name, schema) is None
    )


def test_audit_withholds_paths_when_arguments_or_derived_evidence_are_redacted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import Mock
    from uuid import uuid4
    from preloop.services import policy_evaluator as evaluator
    from preloop.services.sensitive_data import storage

    raw = {"code": 'fetch("/accounts/" + "demo")'}
    binding = inspect_code(raw["code"], PROFILE)
    writer = Mock()
    monkeypatch.setattr(evaluator, "_get_audit_service", lambda: writer)
    monkeypatch.setattr(evaluator, "outbox_enabled", lambda: False)
    monkeypatch.setattr(storage, "has_cached_config", lambda *args: True)
    token = evaluator._inspected_code.set((PROFILE, binding))
    try:
        for hidden in ["code", "requests", None]:
            monkeypatch.setattr(
                storage,
                "apply_storage_redaction",
                lambda account, value, hidden=hidden, **kw: (
                    {"redacted": True} if hidden in value else value
                ),
            )
            evaluator._log_policy_decision_async(
                uuid4(), "execute", "allow", tool_args=raw
            )
            details = (
                writer.log_policy_decision_async.call_args.kwargs["extra_details"] or {}
            )
            assert ("code_inspection" in details) is (hidden is None)
    finally:
        evaluator._inspected_code.reset(token)


def test_local_function_expression_name_has_its_own_scope() -> None:
    result = inspect_code(
        'const f = function fetch(p) { fetch("/zones") }; f("/accounts");', PROFILE
    )
    assert not result["complete"]


@pytest.mark.parametrize(
    "statement",
    [
        "if (!flag) client.put('/x')",
        "void (client.get('/a'), client.put('/x'))",
        "switch (flag) { case true: client.put('/x'); break }",
    ],
)
def test_control_expressions_include_nested_sites(statement: str) -> None:
    reading = inspect_code(statement, PROFILE)
    assert reading["complete"]
    assert {"method": "PUT", "path": "/x", "resolved": True} in reading["requests"]


@pytest.mark.parametrize("expr", ['code == "safe"', 'args.code == "safe"'])
@pytest.mark.parametrize("action", ["deny", "require_approval", "allow"])
def test_simple_code_argument_comparison_is_preserved(expr: str, action: str) -> None:
    from preloop.services.policy.loader import _detect_condition_type
    from preloop.services.policy_evaluator import _evaluate_rule_condition

    assert _detect_condition_type(expr) == "simple"
    for context in [{}, {"_bindings": {"code": {"writes": True}}}]:
        for arg in ["safe", "other"]:
            assert _evaluate_rule_condition(
                expr, "simple", {"code": arg}, context, action
            ) is (arg == "safe")


def test_absolute_fetch_origin_is_unverified() -> None:
    from preloop.services.code_call_inspection import code_binding

    binding = code_binding('fetch("https://example.com/zones/1?q=test")', Profile())
    assert binding["writes"] and not binding["complete"]
    assert binding["requests"] == [
        {"method": "GET", "path": "/zones/1", "resolved": False}
    ]


def test_assignment_target_in_for_of_is_incomplete() -> None:
    reading = inspect_code("for (x of xs) client.get('/x')", PROFILE)
    assert not reading["complete"] and reading["reason"]


GET_ZONES = 'cloudflare.request({method:"GET",path:"/zones"})'
GET_NAMESPACES = (
    'cloudflare.request({method:"GET",path:"/accounts/<id>/storage/kv/namespaces"})'
)
GET_ACCOUNTS = 'cloudflare.request({method:"GET",path:"/accounts"})'
RESPONSE = f"(await {GET_ZONES}).result"
WRITE = 'cloudflare.request({method:"POST",path:"/example"})'


@pytest.mark.parametrize(
    "body,output",
    [
        (f"{RESPONSE}.map(z => VALUE)", "z.name"),
        (f"(await {GET_NAMESPACES}).result.map(n=>VALUE)", "n.title"),
        (f"{RESPONSE}.filter(z => VALUE)", "z.active"),
        (f"{RESPONSE}.reduce((sum,z) => VALUE, 0)", "sum + z.count"),
        (f"{RESPONSE}.find(z => VALUE)", "z.primary"),
        (f"{RESPONSE}.sort((a,b) => VALUE)", "a.rank - b.rank"),
        (f"{RESPONSE}.slice(VALUE)", "1"),
        ("JSON.stringify(VALUE)", RESPONSE),
        (f"{{const {{result}}=await {GET_ZONES};return VALUE}}", "result.length"),
        (f"{{const [first]={RESPONSE};return VALUE}}", "first.name"),
        (f"{RESPONSE}?.map(z=>VALUE)", "z?.name"),
        (f"Promise.all([{GET_ZONES}, VALUE])", GET_ACCOUNTS),
        (f"{{for(const z of {RESPONSE}) {{await VALUE}}}}", GET_ACCOUNTS),
        (f"{{try {{return {RESPONSE}}} catch(e) {{return VALUE}}}}", "[]"),
        (f"{{const rows={RESPONSE};if(!rows.length)return VALUE;return rows}}", "[]"),
        ("`Zones: ${VALUE}`", f"{RESPONSE}.length"),
        (f"{{const label=z=>VALUE;return {RESPONSE}.map(label)}}", "z.name.trim()"),
        (f"Object.keys({RESPONSE}[0]).map(k=>VALUE)", "k.toUpperCase()"),
        (f"{RESPONSE}.map(({{name}})=>VALUE).join(', ')", "name"),
    ],
)
@pytest.mark.parametrize("with_write", [False, True], ids=["read", "write"])
def test_response_processing(body: str, output: str, with_write: bool) -> None:
    """A write at the corresponding expression must be inspected or held."""
    from preloop.services.code_call_inspection import code_binding

    source = "async () => " + body.replace("VALUE", WRITE if with_write else output)
    reading = code_binding(source, Profile(client="cloudflare", request=True))
    assert reading["read_only"] is (not with_write), reading
    if with_write:
        assert not reading["complete"] or any(
            request["method"] == "POST" for request in reading["requests"]
        )
    else:
        assert reading["requests"] and reading["complete"]
        assert all(r["resolved"] and r["method"] == "GET" for r in reading["requests"])


def test_response_path_segment_preserves_method_and_prefix() -> None:
    """Keep the request site resolved when the identifier came from JSON."""
    from preloop.services.code_call_inspection import code_binding

    for method in ("GET", "PUT"):
        source = (
            "async()=>{const id=(await client.get('/accounts')).result[0].id;"
            f"return client.request({{method:'{method}',"
            "path:`/accounts/${id}/storage/kv/namespaces`})}"
        )
        reading = code_binding(source, PROFILE)
        assert reading["complete"] and reading["read_only"] == (method == "GET")
        assert reading["requests"][1] == {
            "method": method,
            "path": "/accounts/{…}/storage/kv/namespaces",
            "resolved": True,
        }


@pytest.mark.parametrize(
    "source",
    [
        "Promise.all(paths.map(p=>client.request({method:m,path:p})))",
        "const alias=client; (await client.get('/x')).map(x=>alias.request(x))",
        "const box={send:client.request.bind(client)}; box.send(options)",
        "const send=(m)=>client.request({method:m, path:'/x'}); send(methods[0])",
        "const rows=await client.get('/x'); rows.map(client.request)",
        "const rows=await client.get('/x'); rows.map(x => client.get('/y'))",
        "const {value} = unknown; client.get('/x')",
        "const JSON=client; JSON.stringify(await client.get('/x'))",
    ],
)
def test_indirect_result_calls_stay_held(source: str) -> None:
    """Unknown callbacks, method selections and client aliases require review."""
    assert not inspect_code(f"async()=>{{{source}}}", PROFILE)["complete"]


@pytest.mark.parametrize(
    "expression",
    [
        "rows.map(a => Boolean(a.id))",
        "rows.filter(Boolean)",
        "rows.map(a => Number(a.count))",
        "rows.map(a => String(a.type).trim())",
        "rows.map(a => parseInt(a.id, 10))",
        "rows.map(a => parseFloat(a.score))",
        "rows.some(a => isNaN(a.value))",
        "rows.every(a => Array.isArray(a.items))",
        "rows.flatMap(a => JSON.parse(a.items))",
        "rows.map(a => JSON.stringify(a))",
        "rows.map(a => Object.keys(a).join(','))",
        "rows.flatMap(a => Object.values(a))",
        "rows.map(a => Object.entries(a).map(([k,v]) => String(v)))",
        "rows.reduce((n,a) => Math.max(n, Math.floor(a.count)), 0)",
        "rows.findIndex(a => Number.isFinite(a.count))",
        "rows.map(a => a.label.replace('-', s => s.toUpperCase()))",
        "rows.forEach(a => Boolean(a.enabled))",
    ],
)
def test_pure_response_calls(expression: str) -> None:
    """Only the original GET contributes to the decision."""
    from preloop.services.code_call_inspection import code_binding

    source = (
        "async()=>{const rows=(await client.get('/items')).result;"
        f"return {expression}}}"
    )
    result = code_binding(source, PROFILE)
    assert result["read_only"] and not result["writes"], result
    assert result["requests"] == [{"method": "GET", "path": "/items", "resolved": True}]


@pytest.mark.parametrize(
    "body",
    [
        "const Boolean=client.post; rows.map(x=>Boolean(x))",
        "const Number=fetch; rows.map(x=>Number(x))",
        "Boolean=client.post; rows.map(x=>Boolean(x))",
        "Math.max=client.request; rows.map(x=>Math.max(x))",
        "const JSON=client; rows.map(x=>JSON.parse(x))",
        "rows.map(Boolean=>Boolean('/write'))",
        "rows.map(({String})=>String('/write'))",
        "function Boolean(x){return client.post(x)} rows.map(Boolean)",
        "rows.map(a=>Boolean(client.post('/write')))",
        "rows.map(a=>parseInt(a.id,fetch('/x',{method:'POST'})))",
        "rows.map(a=>Math.max(a.count,client['request'](a)))",
        "const send=client.request; rows.map(a=>String(send(a)))",
        "const send=fetch; rows.map(send)",
        "rows.map(fetch)",
        "rows.map(a=>JSON.parse(a.text,client.post))",
        "rows.map(a=>JSON.stringify(a,fetch))",
        "rows.map(a=>a.name.replace('x',client.post))",
        "rows.map(a=>Boolean(eval(a.code)))",
        "rows.map(a=>String(Function(a.code)()))",
        "rows.map(a=>Boolean(import(a.url)))",
        "rows.map(a=>Math['max'](a.x))",
        "rows.map(a=>Math.send(a))",
        "rows.map(a=>Boolean(unknown(a)))",
        "rows.map(a=>Array.isArray(client[a.method](a)))",
    ],
)
def test_disguised_response_calls_require_review(body: str) -> None:
    """Built-ins never hide aliases, untrusted callbacks or nested effects."""
    from preloop.services.code_call_inspection import code_binding

    source = "async()=>{const rows=(await client.get('/items')).result;" + body + "}"
    result = code_binding(source, PROFILE)
    assert result["writes"] and not result["read_only"], result


def test_helper_calls_keep_each_site_and_unknown_segments() -> None:
    """Optional query objects and external IDs do not obscure a known verb."""
    from preloop.services.code_call_inspection import code_binding

    source = """
    async () => {
      const report = {};
      const load = async (label, path, query) => {
        try {
          const page = await client.request({path, query, method: 'GET'});
          report[label] = page.items ?? page;
        } catch (err) { report[label] = String(err).slice(0, 40); }
      };
      const id = projectId;
      await load('tasks', '/projects/' + id + '/tasks');
      await load('recent', '/jobs', {limit: 3});
      await load('older', '/jobs', {offset: 3});
      const detail = key => client.get(`/jobs/${key}`);
      await detail(jobId);
      return report;
    }
    """
    result = code_binding(source, PROFILE)
    assert result["read_only"] and not result["writes"], result
    assert [r["path"] for r in result["requests"]] == [
        "/projects/{…}/tasks",
        "/jobs",
        "/jobs",
        "/jobs/{…}",
    ]


def test_repeated_graphql_calls_and_reassigned_results() -> None:
    """A later call still appears after local aggregation and reassignment."""
    from preloop.services.code_call_inspection import code_binding

    source = """
    async () => {
      const run = async (query, variables) => {
        const response = await client.request({
          method: 'POST', path: '/graphql', body: {query, variables}
        });
        return response.data;
      };
      const id = projectId;
      let page = await run('query Jobs { jobs { count } }', {id});
      const totals = {};
      for (const row of page.jobs) {
        totals[row.key] = totals[row.key] || {count: 0};
        totals[row.key].count += row.count;
      }
      page = await run('query Files { files { size } }', {id});
      return page;
    }
    """
    result = code_binding(source, PROFILE)
    assert result["writes"] and not result["read_only"]
    assert (
        result["requests"]
        == [{"method": "POST", "path": "/graphql", "resolved": True}] * 2
    )


@pytest.mark.parametrize(
    "document",
    [
        "query Report { rows }",
        "mutation Update { save }",
        "query One { rows } mutation Two { save }",
    ],
)
def test_graphql_post_remains_a_write(document: str) -> None:
    """A document never changes the policy meaning of POST."""
    from preloop.services.code_call_inspection import code_binding

    result = code_binding(
        "const send=(query, variables)=>client.request({method:'POST',"
        "path:'/graphql',body:{query,variables}});"
        f"send('{document}', {{id: externalId}})",
        PROFILE,
    )
    assert result["complete"] and result["writes"] and not result["read_only"], result


@pytest.mark.parametrize(
    "body",
    [
        "const send=o=>{const alias=o;client.request(alias)};send({path:'/a',method:'GET'})",
        "const send=o=>client.request(o); const a={method:'GET',path:'/a'};"
        "const alias=a; send(alias)",
        "const send=query=>client.request({method:'GET',path:'/a',query});"
        "const q={}; send(q); q.limit=1",
        "const send=q=>{client.get('/a',{query:q}); q.page=3}; send({page:1})",
        "const send=client=>client.get('/a'); send(other)",
        "const send=p=>send(p); send('/a')",
        "const send=method=>client.request({method,path:'/a'}); send(verb)",
        "const send=p=>client.get(p); send(destination)",
        "const send=p=>client.get(p); send(...paths)",
        "const send=p=>client.get('/a'); send(client)",
        "const send=(path,method)=>client.request({method,path}); send('/a')",
        "const send=(path,opts)=>fetch(path,opts); send('/a')",
        "const send=(path,missing)=>missing.map(x=>x); send('/a')",
        "const send=(path,query={})=>client.get(path); send('/a')",
        "let method='GET'; if (enabled) method='DELETE'; client.request({method,path:'/a'})",
        "let path='/a'; path='/b'; client.get(path)",
        "let o={method:'GET',path:'/a'}; o.method='POST'; client.request(o)",
        "const FormData=other; const f=new FormData()",
        "const Blob=other; const b=new Blob([])",
        "const form=new FormData(); form.append('file',client)",
        "const form=new FormData(); form.append('file',...values)",
        "new Blob([unknown()])",
        "const f=new FormData(); const alias=f; fetch('/x',{body:f});"
        "alias.append('key','data')",
        "const method='GET'; const send=method=>client.request({method,path:'/a'});"
        "send()",
        "const send=(path,query)=>client.get(path,{query});send('/a',{nested:client})",
    ],
)
def test_helper_and_upload_uncertainty(body: str) -> None:
    """A known read cannot excuse an unsupported effect."""
    from preloop.services.code_call_inspection import code_binding

    result = code_binding("client.get('/first');" + body, PROFILE)
    assert not result["complete"] and result["writes"] and not result["read_only"], (
        result
    )


@pytest.mark.parametrize("quote", ["'", '"', "`"])
def test_large_multipart_upload(quote: str) -> None:
    """Read past a large string and inspect the whole multipart construction."""
    from preloop.services.code_call_inspection import code_binding

    source = """
      const bundle = 'PAYLOAD';
      client.get('/versions');
      const data = new FormData();
      data.append('info', JSON.stringify({entry:'main.js'}));
      data.append('source', new Blob([bundle], {type:'text/javascript'}), 'main.js');
      client.request({path:'/versions/demo', body:data, method:'PUT'});
    """.replace("'PAYLOAD'", quote + "x" * 133_000 + quote)
    result = code_binding(source, PROFILE)
    assert result["complete"] and result["writes"] and not result["read_only"], result
    assert [(r["method"], r["path"]) for r in result["requests"]] == [
        ("GET", "/versions"),
        ("PUT", "/versions/demo"),
    ]


def test_upload_arguments_are_inspected() -> None:
    """Construction of the body itself can make a write."""
    from preloop.services.code_call_inspection import code_binding

    result = code_binding(
        "const form=new FormData(); form.append('x',new Blob([client.put('/b')]));"
        "client.get('/a',{body:form})",
        PROFILE,
    )
    assert result["writes"] and result["requests"][0]["method"] == "PUT"


def test_deadline_interrupts_first_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """A single token must yield to the CPU budget before syntax checking ends."""
    from preloop.services import code_call_inspection as service

    assert service.MAX_SOURCE >= 256 * 1024
    assert (
        "limit"
        in service.inspect_code("'\\u{".ljust(service.MAX_SOURCE, "f"), PROFILE)[
            "reason"
        ]
    )
    for prefix in ("'", "/*", "`", "id"):
        ticks = iter([0.0, 0.0, 1.0])
        monkeypatch.setattr(
            service, "thread_time", lambda ticks=ticks: next(ticks, 1.0)
        )
        result = service.inspect_code(prefix.ljust(service.MAX_SOURCE, "a"), PROFILE)
        assert result["reason"] == "inspection limit reached"
    assert not service.inspect_code(
        "client.get('/x')".ljust(service.MAX_SOURCE + 1), PROFILE
    )["complete"]


def test_later_writes_stay_visible_after_an_unsupported_statement() -> None:
    """Recovery collects evidence without clearing a previous uncertainty."""
    from preloop.services.code_call_inspection import code_binding

    result = code_binding(
        "client.get('/first'); table[key].value = 1; client.put('/last')", PROFILE
    )
    assert [r["method"] for r in result["requests"]] == ["GET", "PUT"]
    assert result["writes"] and not result["complete"]


def test_reassigned_segment_is_never_substituted() -> None:
    """Neither the initial value nor the last branch is a trusted constant."""
    result = inspect_code(
        "let id = 'first'; if (enabled) id = 'second'; client.get('/jobs/' + id)",
        PROFILE,
    )
    assert result["requests"][0]["path"] == "/jobs/{…}"


def test_no_sites_in_summary() -> None:
    """Even an empty list needs the warning, without the technical reason."""
    from preloop.services.code_call_profiles import inspection_question

    assert inspection_question("execute", inspect_code("unknown()", PROFILE)) == (
        "Allow execute? Preloop could not work out every request in this code, "
        "so read it before approving."
    )


def test_forwarded_optional_query_and_blob_body() -> None:
    """Only an optional query field can safely disregard an omitted argument."""
    result = inspect_code(
        "const get=(path,query)=>client.request({path,query,method:'GET'});"
        "const load=(path,query)=>get(path,query); load('/a');"
        "const send=body=>fetch('/b',{method:'PUT',body}); send(new Blob(['demo']))",
        PROFILE,
    )
    assert result["complete"], result
    assert [r["method"] for r in result["requests"]] == ["GET", "PUT"]


@pytest.mark.parametrize(
    "literal",
    [
        "`PAD${client.put('/nested')}`",
        "'PAD\\'still inside' + client.put('/nested')",
        '"PAD" + client.put("/nested")',
        "`PAD\n${client.put('/nested')}`",
    ],
)
def test_large_literal_boundaries_preserve_writes(literal: str) -> None:
    """No bulk scan may skip interpolations, escaped quotes or adjacent calls."""
    from preloop.services.code_call_inspection import code_binding

    source = "client.get('/first'); const text = " + literal.replace("PAD", "x" * 4096)
    result = code_binding(source, PROFILE)
    assert result["writes"] and not result["read_only"]
    assert [r["method"] for r in result["requests"]] == ["GET", "PUT"]


@pytest.mark.parametrize("client", ["client.request({path:'/a',", "fetch('/a',{"])
@pytest.mark.parametrize("helper", [False, True])
@pytest.mark.parametrize(
    "option",
    [
        "headers:value",
        "headers:{'X-HTTP-Method-Override':value}",
        "headers:{'x-http-method':'DELETE'}",
        "headers:{'X-Method-OVERRIDE':'POST'}",
        "headers:{'x-HTTP-method-Override':'PUT'}",
        "headers:[['X-HTTP-Method','PATCH']]",
        "headers:{label:value}",
        "headers:{query:{id:value}}",
        "body:value",
        "body:{query:{id:value}}",
        "foo:value",
        "foo:{body:{id:value}}",
    ],
)
def test_untrusted_read_options_are_incomplete(
    client: str, helper: bool, option: str
) -> None:
    """Check each option in its request context, even inside a helper."""
    from preloop.services.code_call_inspection import code_binding

    source = client + "method:'GET'," + option + "})"
    if helper:
        source = f"const run=value=>{source}; run(input)"
    result = code_binding(source, PROFILE)
    assert not result["complete"] and result["writes"] and not result["read_only"], (
        result
    )


@pytest.mark.parametrize("client", ["client.request({path:'/a',", "fetch('/a',{"])
@pytest.mark.parametrize(
    "options",
    [
        "method:'GET',query:input",
        "method:'GET',query:{filter:{id:input}}",
        "method:'POST',body:input",
        "method:'POST',body:{variables:{id:input}}",
    ],
)
def test_external_values_in_query_or_write_body(client: str, options: str) -> None:
    """Allow opaque data only where the request permits it."""
    from preloop.services.code_call_inspection import code_binding

    result = code_binding(client + options + "})", PROFILE)
    assert result["complete"] and result["read_only"] == ("GET" in options), result


def test_recheck_shared_option_for_each_use() -> None:
    """An object checked as query data has no special privileges as headers."""
    from preloop.services.code_call_inspection import code_binding

    result = code_binding(
        "const fields={item:input}; fetch('/a',{query:fields});"
        "fetch('/b',{headers:fields})",
        PROFILE,
    )
    assert result["writes"] and not result["complete"]
