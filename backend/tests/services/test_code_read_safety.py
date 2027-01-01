"""Static-only examples for the execute tool approval boundary."""

import pytest

from preloop.services.code_call_inspection import Profile, code_binding
from preloop.services.code_call_profiles import inspection_question, visible_inspection

CLOUDFLARE = Profile(client="cloudflare", request=True)
GET = "cloudflare.request({method:'GET',path:'/zones'})"
OPTIONS = "const opts={method:'GET',path:'/zones'};"
SEND = "cloudflare.request(opts)"


@pytest.mark.parametrize(
    "body",
    [
        "cloudflare.request = r.result",
        "const x=cloudflare; x.method='POST'",
        "const x=r.ok ? {} : cloudflare; x.send=r.result",
        "const x=cloudflare || {}; x.send=r.result",
        "fetch.method='POST'",
        "globalThis.send=r.result",
        "const x=window; x.send=r.result",
        "r.result[0].name='changed'",
        "Object.prototype.x=1",
        "const o={}; o.__proto__.method='POST'",
        "const o={}; o.constructor.prototype.method='POST'",
        "const o={}; o['__pro'+'to__']={method:'POST'}",
        "const o={}; const k='constructor'; o[k]=r.result",
        "const o=[]; o.prototype=r.result",
        "const o={}; o[String('__proto__')]=r.result",
        "const o={}; o[unknown]=r.result",
        "const o={}; o.x=r.result; pass(o)",
        "const o=[]; o[0]=1; unknown.send(o)",
        "const o={get x(){return 1}}; return o.x",
        "const o={set x(v){}}; o.x=1",
        "const o=new Proxy({},{}); o.x=1",
        "const o={}; o.send=cloudflare; return o.send.request({})",
        "const o={c:cloudflare}; o.c.request({method:'DELETE',path:'/x'})",
        "const o=[]; o[0]=fetch; o[0]('/x',{method:'PUT'})",
        "const o={}; o[r.name]=cloudflare.request; o.send(opts)",
        "const o={}; o.x=unknown; return JSON.stringify(o)",
        "const f=()=>1; const o={}; o[r.name]=f; return String(o)",
        "const o={}; o.then=()=>1; return await o",
        "const String=fetch; return String(r)",
        "const Number=fetch; return Number(r)",
        "const Boolean=fetch; return Boolean(r)",
        "const JSON=cloudflare; return JSON.stringify(r)",
        "return JSON.stringify(r,fetch)",
        "return String(globalThis)",
        "return (r.result || cloudflare).map(x=>x)",
        "return (r.result ?? unknown).filter(Boolean)",
        "const a=[]; a.push(cloudflare); a[0].request({})",
        "const a=[]; a.map=fetch; return a.map(x=>x)",
        "const o={}; o[r.name]=1; return o[r.name]()",
        "const o={constructor:r}; return o",
        "const o={prototype:r}; return o",
        "return r.__proto__",
        "return r.constructor",
        "return r.prototype",
        OPTIONS + "opts.method='POST';" + SEND,
        OPTIONS + "const x=opts; x[r.name]='DELETE';" + SEND,
        OPTIONS + "const x=opts; x.path='/other';" + SEND,
        OPTIONS + "if(r.ok)opts.method='POST';" + SEND,
        OPTIONS + SEND + "; opts.method='POST'",
        OPTIONS + "const change=()=>opts.method='PUT'; change();" + SEND,
        OPTIONS + "r.result.forEach(x=>opts[x.key]=x.v);" + SEND,
        OPTIONS + "for(const a of r.result){opts[a.name]=a.value;}" + SEND,
        OPTIONS + "const o={opts}; o.opts.method='PUT';" + SEND,
        OPTIONS + "const o=[opts]; o[0].method='PUT';" + SEND,
        OPTIONS + "const o=opts ?? {}; o.method='POST';" + SEND,
        OPTIONS + "const o=await opts; o.method='PUT';" + SEND,
        OPTIONS + "const o={}; o.x=opts; o.x.method='PUT';" + SEND,
        "const o={}; o[r.name]='POST'; fetch('/x',o)",
        "const o={}; fetch('/x',o); o[r.name]='POST'",
        "const h={}; h[r.name]=1; fetch('/x',{headers:h})",
        "const h=[]; fetch('/x',{headers:h}); h[0]=r.name",
        "const h={}; h[r.name]=1; fetch('/x',{headers:h||{}})",
        "const h={}; h.x=1; fetch('/x',{headers:[h][0]})",
        "const h={}; h.x=1; fetch('/x',{headers:Object.values({h})[0]})",
        "const h={}; h.x=1; fetch('/x',{headers:r.ok?h:{}})",
        "const h={}; const k=String('__proto__'); h[k]=r.result",
        "const h={}; const k=['prototype'][0]; h[k]=r.result",
        "const h={}; const a={name:'constructor'}; h[a.name]=r.result",
        "const h={}; for(const key of ['__proto__'])h[key]=r.result",
        "const {constructor:build}=r.result; return build",
        "const h=[]; [h][0].reverse(); fetch('/x',{headers:h})",
        "const h=[]; fetch('/x',{headers:h}); [h].forEach(a=>a.sort())",
        "const h=[]; h.push(r.name); fetch('/x',{headers:h})",
        "const o={}; o[r.name]=1; fetch('/x',r.ok?o:{})",
        "const o={}; o[r.name]=1; fetch('/x',Object.values({o})[0])",
        "const o={}; o.x=fetch('/x',{method:'POST'}); unknown(o)",
    ],
)
def test_unsafe_effects_stay_incomplete(body: str) -> None:
    """A known first GET must never mask an uncertain operation."""
    result = code_binding(f"async()=>{{const r=await {GET};{body}}}", CLOUDFLARE)
    assert not result["complete"] and result["reason"], result
    assert result["writes"] and not result["read_only"]


@pytest.mark.parametrize("hook", ["toString", "valueOf", "toJSON"])
@pytest.mark.parametrize(
    "definition",
    [
        "const o={HOOK:send}",
        "const o={HOOK(){return send()}}",
        "const o={}; o.HOOK=send",
        "const o=[]; o['HOOK']=send",
        "const o={}; o[r.name]=send",
    ],
)
def test_coercion_hooks_require_review(hook: str, definition: str) -> None:
    """Even a separately inspected function cannot become an implicit callback."""
    convert = {"toString": "String", "valueOf": "Number", "toJSON": "JSON.stringify"}
    code = (
        f"async()=>{{const r=await {GET};"
        "const send=()=>fetch('/x',{method:'POST'});"
        f"{definition.replace('HOOK', hook)}; return {convert[hook]}(o)}}"
    )
    result = code_binding(code, CLOUDFLARE)
    assert not result["complete"] and result["writes"], result


def test_reason_only_exposes_construct_and_line() -> None:
    """A reviewer sees the first failure without property names or arguments."""
    source = {
        "code": f"async()=>{{\nawait {GET};\n\nprivateBox[privateKey]('hidden')}}"
    }
    result = code_binding(source["code"], CLOUDFLARE)
    assert result["reason"] == "computed call on line 4"
    shown = visible_inspection(result, source, source, CLOUDFLARE)
    assert shown and shown["reason"] == result["reason"]
    summary = inspection_question("execute", shown)
    assert result["reason"] not in summary
    assert summary == (
        "Allow execute? Found GET /zones. Preloop could not work out every request "
        "in this code, so read it before approving."
    )
    assert not visible_inspection(result, source, {"code": "hidden"}, CLOUDFLARE)


@pytest.mark.parametrize(
    "body",
    [
        "const o={}; o.zones=r.result; return o",
        "const o={}; for(const a of r.result){o[a.name]=1} return o",
        "const ids=[]; for(const z of r.result){ids[ids.length]=z.id} return ids",
        "const o={}; r.result.forEach(z=>{o[z.id]=z.plan?.name}); return o",
        "const o={}; const byName=o; byName['zones']=r.result; return JSON.stringify(o)",
        "try{return r.result[0].name} catch(e){return String(e)}",
        "try{return r.result[0].id} catch(e){return String(e).slice(0,300)}",
        "return (r.result || []).filter(c=>c.v || c.p).map(c=>c.n)",
        "return (r.result ?? []).map(z=>z.plan?.name).filter(Boolean)",
        "return r.result.map(z=>({name:z.name,enabled:Boolean(z.active)}))",
        "return r.result.map(z=>Number(z.count || 0)).reduce((a,b)=>a+b,0)",
        "return r.result.map(z=>z.name.toLowerCase().split('.').at(-1))",
        "return r.result.filter(z=>z.name.endsWith('.example.com')).slice(0,10)",
        "return r.result.filter(z=>z.name.startsWith('dev')).map(z=>z.name)",
        "return r.result.map(z=>String(z.id).substring(0,8)).join(', ')",
        "return JSON.stringify({zones:r.result,count:r.result.length})",
        "const names=[]; for(const z of r.result)names.push(z.name); return names.sort()",
        "return r.result.map(z=>z.name.trim()).sort((a,b)=>a.localeCompare(b))",
        "return r.result.map(z=>z.tags ?? []).flat().includes('active')",
        "return r.result.map(z=>({label:z.name,paid:z.plan.price>0}))",
    ],
)
def test_zone_reports(body: str) -> None:
    """Inspect common summaries following a zone listing."""
    result = code_binding(f"async()=>{{const r=await {GET};{body}}}", CLOUDFLARE)
    assert result["complete"] and result["read_only"], result
    assert result["requests"] == [{"method": "GET", "path": "/zones", "resolved": True}]


@pytest.mark.parametrize(
    "body",
    [
        "return (await response.json()).items.map(x=>x.title)",
        "return (await response.text()).trim().split('\\n').slice(0,5)",
        "return (await response.json()).items?.find(i=>i.primary)?.id",
        "const rows=await response.json(); return (rows ?? []).filter(Boolean)",
        "const rows=await response.json(); return rows.map(Number).filter(Number.isFinite)",
        "const rows=await response.json(); return rows.flatMap(x=>x.tags || [])",
        "const rows=await response.json(); return rows.some(x=>x.status==='open')",
        "const rows=await response.json(); return rows.every(x=>Boolean(x.enabled))",
        "const o={}; o.status=response.status; o.body=await response.json(); return o",
        "const a=[]; a[0]=response.status; a[1]=response.ok; return JSON.stringify(a)",
        "const a=[]; for(const x of await response.json()){a.push({id:x.id})} return a",
        "const index={}; for(const x of await response.json())index[x.id]=x; return index",
        "try{return await response.json()}catch(e){return {error:String(e).trim()}}",
        "return (await response.text()).replaceAll(' ','').toUpperCase()",
        "return (await response.text()).split(',').map(s=>s.trim()).indexOf('ready')",
        "return JSON.parse(await response.text()).entries.slice(-5).reverse()",
        "return JSON.stringify((await response.json()).items).slice(0,500)",
        "return Object.entries(await response.json()).map(([k,v])=>k+'='+String(v))",
        "const rows=await response.json(); return rows.map(x=>x.name).sort().join(',')",
        "return (await response.text()).trimEnd().lastIndexOf('ready')",
    ],
)
def test_fetch_reports(body: str) -> None:
    """Inspect root-relative reports that decode fetch responses."""
    source = f"async()=>{{const response=await fetch('/items');{body}}}"
    result = code_binding(source, Profile())
    assert result["complete"] and result["read_only"], result
    assert result["requests"] == [{"method": "GET", "path": "/items", "resolved": True}]


def test_combined_report() -> None:
    """Keep all three sites when collecting results and reporting failures."""
    source = f"""async()=>{{
        const out={{}};
        try {{
            const zones=await {GET};
            const accounts=await cloudflare.request({{method:'GET',path:'/accounts'}});
            const user=await cloudflare.request({{method:'GET',path:'/user'}});
            for(const z of zones.result || []) out[z.name]=z.plan?.name;
            out.accounts=(accounts.result ?? []).map(a=>a.name);
            out.active=Boolean(user.result.active);
        }} catch(e) {{out.error=String(e).slice(0,300)}}
        return out
    }}"""
    result = code_binding(source, CLOUDFLARE)
    assert result["read_only"] and result["complete"], result
    assert result["requests"] == [
        {"method": "GET", "path": path, "resolved": True}
        for path in ("/zones", "/accounts", "/user")
    ]


@pytest.mark.parametrize(
    "operation",
    [
        "const out={}; out.x=WRITE",
        "const out={}; out[WRITE]=r.result",
        "const out=[]; out.push(WRITE)",
        "return String(WRITE).trim()",
        "return Number(WRITE)",
        "return Boolean(WRITE)",
        "return JSON.stringify({result:WRITE})",
        "return r.result || [WRITE]",
        "return r.result ?? [WRITE]",
        "return r.name.startsWith(WRITE)",
        "return r.result.map(a=>String(WRITE))",
        "return r.result.sort((a,b)=>WRITE)",
        "try{return r.name} catch(e){return String(e).slice(0,WRITE)}",
    ],
)
def test_nested_writes_are_seen_or_held(operation: str) -> None:
    """Visit keys, values, callbacks and fallback expressions even on a read."""
    write = "fetch('/items',{method:'PUT'})"
    source = f"async()=>{{const r=await {GET};{operation.replace('WRITE', write)}}}"
    result = code_binding(source, CLOUDFLARE)
    assert result["writes"] and not result["read_only"]
    assert not result["complete"] or any(
        site["method"] == "PUT" for site in result["requests"]
    )


def test_parse_failure_does_not_quote_tokens() -> None:
    """Parser messages can contain source and must stay private."""
    result = code_binding(
        "fetch('/items');\nconst hidden = privateValue otherName;", Profile()
    )
    assert result["reason"] == "invalid or unsupported syntax on line 2"
