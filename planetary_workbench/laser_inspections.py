"""Local first-use records for frozen LOLA checks, independent of import paths.

The acquisition fingerprint is still the provenance of a collection. This
separate ledger indexes only identities, never heights, native names or paths.
Only the final-check group in the AOI contributes orbit / shot identities.
"""
from contextlib import closing
from hashlib import sha256
import json
import sqlite3

from . import laser, laser_points, laser_split
from .auditstate import fingerprint
from .domain import ValidationError
from .production import directory, document

NAME = "laser-receipts.sqlite"
STALE = "同源数据、终检轨道或光斑已用于其他版本。请重新检查方案并核对复用提示。"
BROKEN = "无法核对激光点终检使用记录。请恢复原收据和冻结点集，或先用调参组检验。"


def receipt(folder):
    path = folder/"final-inspection.json"
    if path.is_symlink():
        raise ValidationError("终检记录路径无效")
    if path.exists():
        return _checked(document(path))


def _checked(data):
    if not isinstance(data,dict) or not isinstance(data.get("assessment"),str) or not data["assessment"]:
        raise ValidationError(BROKEN)
    return data


def _split(folder,source,verify=None):
    stamp = document(folder/"frozen.json")["reviewed"]
    path,_,split = laser.partition(folder.parent.parent,folder.name,stamp,verify)
    if path!=folder or (source is not None and source!=split["source"]):
        raise ValidationError("终检点集与冻结来源不一致，请重新检查方案。")
    return split


def _token(kind,key):
    return sha256((kind+":"+key).encode("utf8")).digest()


def _orbits(split):
    return [(k,n) for k,role,n,_ in split["groups"] if role=="check" and n]


def _batches(folder,split,poll):
    """Yield lookup / insertion keys. Never select a withheld height.

    With UTC and channel the importer stores a canonical shot ID. Two timed
    observations at the same coordinates need not be the same shot. If either
    side lacks timing, conservatively check the position as well, independent
    of a user-provided ID. Longitude is immaterial at a pole.
    """
    orbits = _orbits(split)
    if sum(n for _,n in orbits)!=split["summary"]["check"]["core"]:
        raise ValidationError(BROKEN)
    keys = [_token("source",split["source"]),_token("points",split["content"])]
    for orbit,_ in orbits:
        keys.append(_token("orbit",str(orbit)))
        if len(keys)>=512:
            yield keys,keys
            keys=[]
    if keys:
        yield keys,keys
    find,save=[],[]
    with closing(laser_points.readonly(folder/"spots.db")) as points:
        for orbit,expected in orbits:
            poll()
            rows=points.execute("SELECT id,utc,channel,lon,lat FROM spots WHERE orbit=? AND core=1",(orbit,))
            count=0
            for sid,time,channel,lon,lat in rows:
                x=0 if abs(lat)==90 else round(lon*1e9)
                xy=f"{(x+180000000000)%360000000000}:{round(lat*1e9)}"
                fallback=_token("untimed",xy)
                positioned=_token("position",xy)
                if time and channel:
                    shot=_token("shot",sid)
                    find.extend((shot,fallback))
                    save.extend((shot,positioned))
                else:
                    find.extend((positioned,fallback))
                    save.append(fallback)
                count+=1
                if len(find)>=512:
                    poll()
                    yield find,save
                    find,save=[],[]
            if count!=expected:
                raise ValidationError("终检轨道的区内光斑数量与冻结记录不符。")
    if find:
        yield find,save


def _setup(db):
    db.execute("CREATE TABLE IF NOT EXISTS claims(id INTEGER PRIMARY KEY, assessment TEXT NOT NULL UNIQUE, "
               "receipt TEXT NOT NULL, comparison INTEGER NOT NULL)")
    # Two pre-upgrade receipts may both have called the same sample fresh.
    # Keep both claims to avoid deciding independence by directory order.
    db.execute("CREATE TABLE IF NOT EXISTS used(token BLOB NOT NULL, id INTEGER NOT NULL, PRIMARY KEY(token,id)) WITHOUT ROWID")
    db.execute("CREATE TABLE IF NOT EXISTS indexed(folder TEXT PRIMARY KEY, source TEXT NOT NULL) WITHOUT ROWID")


def _key(folder):
    return fingerprint([folder.parent.parent.name,folder.name])


def _scan(db,folder,split,poll,*,assessment="",claim=None,repeated=False,legacy=False):
    """Read each input batch once. A late collision rolls back the entire claim."""
    if claim:
        assessment=claim["assessment"]
        saved={k:claim[k] for k in ("assessment","run","created") if k in claim}
        db.execute("INSERT OR IGNORE INTO claims(assessment,receipt,comparison) VALUES(?,?,?)",
                   (assessment,json.dumps(saved,ensure_ascii=False),int(repeated)))
    entry=db.execute("SELECT id FROM claims WHERE assessment=?",(assessment,)).fetchone()
    ident=entry[0] if entry else None
    previous=None
    for keys,save in _batches(folder,split,poll):
        if not legacy and not previous:
            params=",".join("?" for _ in keys)
            # A later comparison may introduce a previously absent fallback
            # identity (e.g. UTC was stripped). Don't retroactively mark the
            # earlier run as reused. Conflicting pre-upgrade first uses count
            # in both directions, regardless of the migration order.
            row=db.execute("SELECT receipt FROM used JOIN claims USING(id) WHERE assessment!=? "
                           "AND (comparison=0 OR ? IS NULL OR id<?) "
                           f"AND token IN ({params}) LIMIT 1",(assessment,ident,ident,*keys)).fetchone()
            if row:
                previous=_checked(json.loads(row[0]))
                if not claim:
                    return previous
                if not repeated:
                    raise ValidationError(STALE)
        if claim:
            if repeated and not legacy:
                # Only record shots or identifiers that are new to this comparison.
                db.executemany("INSERT INTO used SELECT ?,? WHERE NOT EXISTS (SELECT 1 FROM used WHERE token=?)",
                               ((key,ident,key) for key in save))
            else:
                db.executemany("INSERT OR IGNORE INTO used VALUES(?,?)",((key,ident) for key in save))
    if claim:
        db.execute("INSERT OR IGNORE INTO indexed VALUES(?,?)",(_key(folder),split["source"]))
        if not previous:
            # A retry after a failed JSON write still refers to its first run.
            row=db.execute("SELECT receipt FROM claims WHERE id=?",(ident,)).fetchone()
            return _checked(json.loads(row[0]))
    return previous


def _legacy(root,db,poll):
    """Link a pre-ledger receipt only through its authenticated frozen dataset."""
    known,sources=set(),set()
    if db is not None:
        for key,source in db.execute("SELECT folder,source FROM indexed"):
            known.add(key)
            sources.add(source)
    base=directory(root,"laser")
    old={}
    try:
        archives=directory(base,".inspections")
    except KeyError:
        archives=None
    if archives:
        for p in archives.iterdir():
            if laser.SHA.fullmatch(p.name) and p.name not in sources and not p.is_symlink() and p.is_dir():
                prior=receipt(p)
                if prior:
                    old[p.name]=prior
    for task in base.iterdir():
        if task.name.startswith(".") or task.is_symlink() or not task.is_dir():
            continue
        saved=task/"datasets"
        if saved.is_symlink() or not saved.is_dir():
            continue
        for folder in saved.iterdir():
            poll()
            if (not laser.HEX.fullmatch(folder.name) or folder.is_symlink()
                    or not folder.is_dir() or _key(folder) in known):
                continue
            first=receipt(folder)
            if not first and old and (folder/"frozen.json").is_file():
                first=old.get(document(folder/"frozen.json")["source"])
            if first:
                yield folder,_split(folder,None,verify=poll),first


def _read(root,db,folder,split,assessment,poll):
    if db is not None and db.execute("SELECT 1 FROM used LIMIT 1").fetchone():
        result=_scan(db,folder,split,poll,assessment=assessment)
        if result:
            return result
    # Old receipts have no observation IDs. An anonymous temporary DB is
    # discarded on close, so preview never records a new exposure or migration.
    with closing(sqlite3.connect("")) as temp:
        pending=False
        requested={k for k,_ in _orbits(split)}
        for previous,groups,first in _legacy(root,db,poll):
            if first["assessment"]==assessment:
                continue
            if (groups["content"]==split["content"] or groups["source"]==split["source"]
                    or any(k in requested for k,_ in _orbits(groups))):
                return first
            if not pending:
                _setup(temp)
                pending=True
            _scan(temp,previous,groups,poll,claim=first,legacy=True)
        if pending:
            return _scan(temp,folder,split,poll,assessment=assessment)


def lookup(root,folder,source,*,assessment="",claim=None,repeated=False,poll=lambda:None):
    """Preview is read-only. Recheck, import legacy usage and claim atomically."""
    try:
        split=_split(folder,source)
        if claim and laser_split.comparison_only(split):
            raise ValidationError("高程对照点集不能登记为终检使用记录")
        base=directory(root,"laser")
        archive=base/".inspections"
        if archive.is_symlink():
            raise ValidationError("终检记录路径无效")
        dest=archive/NAME
        if any(dest.with_name(NAME+end).is_symlink() for end in ("","-wal","-shm","-journal")):
            raise ValidationError("激光点终检使用记录路径无效")
        if not claim and not dest.exists():
            return _read(root,None,folder,split,assessment,poll)
        mode="rwc" if claim else "ro"
        with closing(sqlite3.connect(dest.resolve().as_uri()+"?mode="+mode,uri=True)) as db, db:
            db.execute("PRAGMA trusted_schema=OFF")
            version=db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0,1):
                raise ValidationError("终检使用记录版本不兼容，请用相应版本的工作台核对。")
            if claim is None:
                return _read(root,db,folder,split,assessment,poll)
            # Leave an empty but readable schema after cancellation of the
            # very first check. Never recreate individual lost receipt tables.
            if version==0:
                db.execute("BEGIN IMMEDIATE")
                # Another process may have initialized the ledger while we waited.
                if not db.execute("PRAGMA user_version").fetchone()[0]:
                    if db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                        raise ValidationError(BROKEN)
                    _setup(db)
                    db.execute("PRAGMA user_version=1")
                db.commit()
            db.execute("BEGIN IMMEDIATE")
            for previous,groups,first in _legacy(root,db,poll):
                _scan(db,previous,groups,poll,claim=first,legacy=True)
            previous=_scan(db,folder,split,poll,claim=claim,repeated=repeated)
            poll()
            return previous
    except InterruptedError:
        raise
    except (sqlite3.Error,OSError,KeyError,TypeError,json.JSONDecodeError) as exc:
        if isinstance(exc,sqlite3.OperationalError) and "locked" in str(exc):
            raise ValidationError("还有终检在登记使用记录，请稍后重新检查方案。") from exc
        raise ValidationError(BROKEN) from exc
