"""Export the catalogue as a static HTML site: one index.html + covers/.

The page works offline, from a USB stick or any web host: no server, no
external scripts or fonts, the data embedded as JSON. Covers are COPIED next
to the page (the catalogue's own store may live in a synced folder that the
person you hand the export to does not have).

Copies of one title on several drives are merged, as in the app's gallery.
Hidden rows (marked as junk) are left out unless include_hidden=True.
"""
from __future__ import annotations

import datetime
import json
import re
import shutil
from pathlib import Path

from media_catalog import covers

TYPES = [("movie", "Filmes"), ("series", "Séries"), ("game", "Jogos"),
         ("album", "Álbuns")]


def _dup_key(typ, title, year, platform, artist, ident) -> str:
    """Same identity rule as the app's gallery (app._dup_key)."""
    if ident and ident.split(":", 1)[0] in ("tmdb", "tmdbtv", "igdb", "mbid"):
        return ident
    norm = re.sub(r"[^a-z0-9]", "", (title or "").lower())
    return f"{typ}|{norm}|{year or platform or artist or ''}"


def _link(typ: str, ident: str | None) -> str | None:
    if not ident or ":" not in ident:
        return None
    kind, val = ident.split(":", 1)
    return {"tmdb": f"https://www.themoviedb.org/movie/{val}",
            "tmdbtv": f"https://www.themoviedb.org/tv/{val}",
            "mbid": f"https://musicbrainz.org/release-group/{val}"}.get(kind)


def build_items(conn, include_hidden: bool = False) -> list[dict]:
    rows = conn.execute(
        "SELECT type, title, artist, year, platform, genre, size_bytes,"
        " drive_label, rel_path, cover_path, identifier, status, mtime,"
        " has_subtitles, extra_json, provider FROM works"
        + ("" if include_hidden else " WHERE COALESCE(hidden,0)=0")
        + " ORDER BY type, title COLLATE NOCASE").fetchall()
    groups: dict[str, dict] = {}
    for (typ, title, artist, year, platform, genre, size, drive, rel, cover,
         ident, status, mtime, subs, extra, provider) in rows:
        key = _dup_key(typ, title, year, platform, artist, ident)
        g = groups.get(key)
        if g is None:
            try:
                ex = json.loads(extra) if extra else {}
            except ValueError:
                ex = {}
            if not isinstance(ex, dict):
                ex = {}
            g = groups[key] = {
                "type": typ, "title": title or "", "artist": artist or "",
                "year": year, "platform": platform or "", "genre": genre or "",
                "status": status or "", "subs": bool(subs),
                "overview": (ex.get("overview") or "")[:1200],
                "rating": ex.get("vote_average"),
                "seasons": ex.get("have_seasons"),
                "episodes": ex.get("have_episodes"),
                "link": _link(typ, ident),
                "_cover": cover, "mtime": mtime or 0, "copies": []}
        g["copies"].append({"drive": drive, "path": rel.replace("\\", "/"),
                            "size": size or 0})
        if not g["_cover"] and cover:
            g["_cover"] = cover
        for k, v in (("year", year), ("genre", genre), ("artist", artist)):
            if not g[k] and v:
                g[k] = v
        if status and not g["status"]:
            g["status"] = status
        g["mtime"] = max(g["mtime"], mtime or 0)
    return list(groups.values())


def export_html(conn, out_dir: Path, include_hidden: bool = False,
                progress=None) -> dict:
    out_dir = Path(out_dir)
    cov_dir = out_dir / "covers"
    cov_dir.mkdir(parents=True, exist_ok=True)
    items = build_items(conn, include_hidden)

    copied: dict[str, str] = {}             # stored name -> covers/<file>
    used: dict[str, Path] = {}              # file in covers/ -> its source
    missing = 0
    total = len(items)
    for i, it in enumerate(items):
        name = it.pop("_cover")
        it["cover"] = None
        if name:
            if name not in copied:
                src = covers.resolve(name)
                if src is None:
                    copied[name] = ""
                    missing += 1
                else:
                    fname = src.name
                    # legacy stores can hold different files with one name
                    if fname in used and used[fname] != src:
                        fname = f"{len(used)}_{fname}"
                    dst = cov_dir / fname
                    if fname not in used and (
                            not dst.exists()
                            or dst.stat().st_size != src.stat().st_size):
                        shutil.copy2(src, dst)
                    used[fname] = src
                    copied[name] = f"covers/{fname}"
            it["cover"] = copied[name] or None
        if progress and i % 200 == 0:
            progress(i, total)

    # covers left over from an earlier export of the same folder
    for f in cov_dir.iterdir():
        if f.is_file() and f.name not in used:
            f.unlink()

    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    data = json.dumps({"items": items, "types": TYPES, "generated": stamp},
                      ensure_ascii=False, separators=(",", ":"))
    # a title containing "</script>" must not end the data block early
    data = data.replace("</", "<\\/")
    (out_dir / "index.html").write_text(_PAGE.replace("/*DATA*/", data),
                                        encoding="utf-8")
    if progress:
        progress(total, total)
    size = sum(f.stat().st_size for f in out_dir.rglob("*") if f.is_file())
    return {"path": str(out_dir / "index.html"), "titles": len(items),
            "covers": len(used), "missing_covers": missing, "bytes": size}


_PAGE = r"""<!DOCTYPE html>
<html lang="pt">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Media Catalog</title>
<style>
:root{--bg:#f6f6f4;--fg:#1d1d1f;--mut:#6e6e73;--card:#fff;--line:#e3e3e0;--acc:#2f6fdb}
@media (prefers-color-scheme:dark){:root{--bg:#161617;--fg:#f2f2f2;--mut:#a1a1a6;--card:#232325;--line:#38383a;--acc:#5b8ff0}}
*{box-sizing:border-box}
body{margin:0;font:15px/1.4 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--fg)}
header{position:sticky;top:0;z-index:5;background:var(--bg);border-bottom:1px solid var(--line);padding:14px 20px 10px}
h1{font-size:20px;margin:0 0 10px}
h1 small{font-weight:400;color:var(--mut);font-size:13px;margin-left:8px}
.tabs{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px}
.tabs button{border:1px solid var(--line);background:var(--card);color:var(--fg);border-radius:999px;padding:5px 12px;cursor:pointer;font:inherit}
.tabs button.on{background:var(--acc);border-color:var(--acc);color:#fff}
.bar{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.bar input,.bar select{font:inherit;padding:6px 10px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--fg)}
.bar input{flex:1;min-width:200px}
#count{color:var(--mut);font-size:13px}
main{padding:16px 20px;display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:16px}
.card{cursor:pointer}
.cv{aspect-ratio:2/3;border-radius:8px;overflow:hidden;background:var(--line);display:flex;align-items:center;justify-content:center;text-align:center;padding:8px;color:#fff;font-weight:600;position:relative}
.cv.sq{aspect-ratio:1}
.cv img{width:100%;height:100%;object-fit:cover;position:absolute;inset:0}
.badge{position:absolute;top:6px;right:6px;background:rgba(0,0,0,.65);color:#fff;font-size:11px;border-radius:6px;padding:1px 6px}
.t{font-weight:600;margin-top:6px;font-size:14px;overflow:hidden;text-overflow:ellipsis;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical}
.s{color:var(--mut);font-size:12.5px}
#more{grid-column:1/-1;justify-self:center;font:inherit;padding:8px 18px;border-radius:8px;border:1px solid var(--line);background:var(--card);color:var(--fg);cursor:pointer}
dialog{border:none;border-radius:14px;max-width:760px;width:92vw;padding:0;background:var(--card);color:var(--fg)}
dialog::backdrop{background:rgba(0,0,0,.5)}
.dl{display:flex;gap:20px;padding:20px}
.dl .cv{width:200px;flex:none}
.dl h2{margin:0 0 4px;font-size:20px}
.dl p{margin:8px 0}
.cp{font-size:12.5px;color:var(--mut);word-break:break-all;margin:2px 0}
.x{float:right;border:none;background:none;font-size:22px;cursor:pointer;color:var(--mut)}
a{color:var(--acc)}
@media (max-width:560px){.dl{flex-direction:column}.dl .cv{width:60%}}
</style>
</head>
<body>
<header>
  <h1>🎬 Media Catalog <small id="gen"></small></h1>
  <div class="tabs" id="tabs"></div>
  <div class="bar">
    <input id="q" type="search" placeholder="Procurar título, artista, plataforma, drive…">
    <select id="plat"></select>
    <select id="st">
      <option value="">Todos os estados</option>
      <option value="todo">⬜ Por ver / jogar</option>
      <option value="done">✅ Feito</option>
      <option value="want">⭐ Wishlist</option>
    </select>
    <select id="sort">
      <option value="title">Título A–Z</option>
      <option value="year">Ano (recente)</option>
      <option value="size">Tamanho</option>
      <option value="new">Recém-adicionados</option>
    </select>
    <span id="count"></span>
  </div>
</header>
<main id="grid"></main>
<dialog id="dlg"></dialog>
<script id="data" type="application/json">/*DATA*/</script>
<script>
const D = JSON.parse(document.getElementById('data').textContent);
const ICON = {movie:'🎬', series:'📺', game:'🎮', album:'💿'};
const COLOR = {movie:'#5d4037', series:'#0d47a1', game:'#1b5e20', album:'#4a148c'};
const PAGE = 120;
let tab = 'all', shown = PAGE;
const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const human = n => { if (!n) return ''; const u=['B','KB','MB','GB','TB']; let i=0; while (n>=1024 && i<4) {n/=1024;i++} return n.toFixed(i>2?1:0)+' '+u[i]; };
const size = it => it.copies.reduce((a,c) => a + c.size, 0);
const fold = s => String(s ?? '').normalize('NFD').replace(/[̀-ͯ]/g,'').toLowerCase();
D.items.forEach(it => it._q = fold([it.title, it.artist, it.platform, it.genre, it.year,
  ...it.copies.map(c => c.drive + ' ' + c.path)].join(' ')));
$('gen').textContent = D.items.length.toLocaleString('pt-PT') + ' títulos · exportado ' + D.generated;

function tabs() {
  const n = t => D.items.filter(i => t === 'all' || i.type === t).length;
  $('tabs').innerHTML = [['all','Tudo'], ...D.types].filter(([t]) => n(t))
    .map(([t,l]) => `<button data-t="${t}" class="${t===tab?'on':''}">${t==='all'?'':ICON[t]+' '}${l} · ${n(t).toLocaleString('pt-PT')}</button>`).join('');
  const plats = [...new Set(D.items.filter(i => tab==='all' || i.type===tab).map(i => i.platform).filter(Boolean))].sort();
  const cur = $('plat').value;
  $('plat').innerHTML = '<option value="">Todas as plataformas</option>' + plats.map(p => `<option${p===cur?' selected':''}>${esc(p)}</option>`).join('');
  $('plat').style.display = plats.length ? '' : 'none';
}
function filtered() {
  const q = fold($('q').value).split(/\s+/).filter(Boolean), p = $('plat').value, st = $('st').value;
  let r = D.items.filter(i => (tab==='all' || i.type===tab) && (!p || i.platform===p)
    && (!st || (st==='todo' ? !i.status : i.status===st)) && q.every(w => i._q.includes(w)));
  const s = $('sort').value;
  const by = {title:(a,b)=>a.title.localeCompare(b.title,'pt'), year:(a,b)=>(b.year||0)-(a.year||0),
              size:(a,b)=>size(b)-size(a), new:(a,b)=>b.mtime-a.mtime}[s];
  return r.sort(by);
}
function cover(it, cls='') {
  const sq = it.type === 'album' ? ' sq' : '';
  const badge = it.copies.length > 1 ? `<span class="badge">${it.copies.length}×</span>` : '';
  return `<div class="cv${sq} ${cls}" style="background:${COLOR[it.type]||'#444'}">${esc(it.title)}`
    + (it.cover ? `<img loading="lazy" src="${esc(it.cover)}" alt="" onerror="this.remove()">` : '') + badge + '</div>';
}
function sub(it) {
  return [it.artist, it.platform, it.year, it.status==='done'?'✅':it.status==='want'?'⭐':''].filter(Boolean).join(' · ');
}
function render() {
  const r = filtered();
  $('count').textContent = r.length.toLocaleString('pt-PT') + ' resultado(s)';
  $('grid').innerHTML = r.slice(0, shown).map((it, k) =>
    `<div class="card" data-k="${k}">${cover(it)}<div class="t">${esc(it.title)}</div><div class="s">${esc(sub(it))}</div></div>`).join('')
    + (r.length > shown ? `<button id="more">Mostrar mais (${(r.length-shown).toLocaleString('pt-PT')})</button>` : '');
  $('grid').onclick = e => {
    if (e.target.id === 'more') { shown += PAGE * 2; render(); return; }
    const c = e.target.closest('.card'); if (c) detail(r[+c.dataset.k]);
  };
}
function detail(it) {
  const meta = [ICON[it.type], it.artist, it.platform, it.year, it.genre].filter(Boolean).map(esc).join(' · ');
  const extra = [];
  if (it.rating) extra.push('★ ' + Number(it.rating).toFixed(1));
  if (it.seasons) extra.push('Temporadas no disco: ' + esc([].concat(it.seasons).join(', ')));
  if (it.episodes) extra.push(esc(it.episodes) + ' episódios');
  if (it.subs) extra.push('🔤 legendas');
  if (it.status) extra.push(it.status === 'done' ? '✅ feito' : '⭐ wishlist');
  $('dlg').innerHTML = `<div class="dl">${cover(it)}<div style="flex:1;min-width:0">
    <button class="x" onclick="dlg.close()">×</button>
    <h2>${esc(it.title)}</h2><div class="s">${meta}</div>
    ${extra.length ? `<p class="s">${extra.join(' · ')}</p>` : ''}
    ${it.overview ? `<p>${esc(it.overview)}</p>` : ''}
    ${it.link ? `<p><a href="${esc(it.link)}" target="_blank" rel="noopener">🔗 Ver online</a></p>` : ''}
    <p><b>Cópias (${it.copies.length}) · ${human(size(it))}</b></p>
    ${it.copies.map(c => `<div class="cp">📀 <b>${esc(c.drive)}</b> · ${esc(c.path)} ${c.size ? '· ' + human(c.size) : ''}</div>`).join('')}
  </div></div>`;
  $('dlg').showModal();
}
$('dlg').onclick = e => { if (e.target.id === 'dlg') $('dlg').close(); };
$('tabs').onclick = e => { const b = e.target.closest('button'); if (!b) return; tab = b.dataset.t; $('plat').value=''; shown = PAGE; tabs(); render(); };
['q','plat','st','sort'].forEach(id => $(id).addEventListener('input', () => { shown = PAGE; render(); }));
tabs(); render();
</script>
</body>
</html>
"""
