// The official Node binding also ships the Rust engine for Windows.
import { readFileSync } from "node:fs";
import { connect } from "@tursodatabase/database";

const cjk = /[\p{Script=Han}\p{Script=Hangul}\p{Script=Hiragana}\p{Script=Katakana}]/u;

async function save(db, r) {
    const { page_size } = await db.prepare("PRAGMA page_size").get();
    const cap = Math.floor(r.bytes / page_size);
    if (!Number.isSafeInteger(cap) || cap <= 0) throw new Error("invalid capacity");
    await db.exec("PRAGMA max_page_count=" + cap);
    await db.exec("CREATE TABLE IF NOT EXISTS pages (id INTEGER PRIMARY KEY, url TEXT UNIQUE, " +
        "title TEXT, body TEXT, lang TEXT, stamp INTEGER, heading TEXT, words TEXT)");
    await db.exec("CREATE INDEX IF NOT EXISTS page_index ON pages USING fts (heading, words) " +
        "WITH (weights = 'heading=8.0,words=1.0')");
    // after the schema: a skipped first write left a new file without the pages table, so lookups failed
    if (r.stamp > r.now || r.stamp < r.since) return [];
    const compact = await insert(db, r, cap);
    try {
        if (compact) await db.exec("OPTIMIZE INDEX page_index");
    } finally {
        await db.exec("PRAGMA wal_checkpoint(TRUNCATE)");
    }
    return [];
}

async function insert(db, r, cap, retry = false) {
    let evict = 0, n = 0;
    await db.exec("BEGIN IMMEDIATE");
    try {
        // queues in other clients can finish first. keep the first commit on an exact tie.
        const previous = await db.prepare("SELECT stamp FROM pages WHERE url=?").get(r.url);
        if (previous?.stamp >= r.stamp && previous.stamp <= r.now) {
            await db.exec("COMMIT");
            return false;
        }
        await db.prepare("DELETE FROM pages WHERE url=? OR stamp<?").run(r.url, r.since);
        ({ n } = await db.prepare("SELECT count(*) AS n FROM pages").get());
        const { page_count } = await db.prepare("PRAGMA page_count").get();
        const { freelist_count } = await db.prepare("PRAGMA freelist_count").get();
        const headroom = Math.min(cap * .5, Math.max(cap * .25, 100));
        evict = Math.max(n - r.maxPages + 1, page_count - freelist_count > cap - headroom ? Math.floor(n / 4) + 1 : 0);
        if (retry) evict = Math.max(evict + 1, Math.ceil(n / 2));
        if (evict > 0) {
            await db.prepare("DELETE FROM pages WHERE id IN (SELECT id FROM pages ORDER BY stamp,id LIMIT ?)").run(evict);
        }
        await db.prepare("INSERT INTO pages(url,title,body,lang,stamp,heading,words) VALUES(?,?,?,?,?,?,?)")
            .run(r.url, r.title, r.body, r.lang, r.stamp, r.heading, r.words);
        await db.exec("COMMIT");
        return evict > 0;
    } catch (error) {
        // A full database can already have rolled back the entire transaction.
        if (db.inTransaction) await db.exec("ROLLBACK");
        if (!retry && evict < n && /database or disk is full/i.test(error.message)) {
            return insert(db, r, cap, true);
        }
        throw error;
    }
}

async function lookup(db, r) {
    const words = r.words.filter(w => w && /^[\p{Letter}\p{Number}\p{Mark}]+$/u.test(w));
    if (!words.length || !r.roots.length) return [];
    const phrase = words.filter(w => !cjk.test(w)).map(w => '"' + w + '"').join(" AND ");
    // Reuse ?1 for the score and match so Turso can choose the same index.
    const values = [];
    const bind = value => "?" + values.push(value);
    const where = [];
    if (phrase) where.push("fts_match(heading,words," + bind(phrase) + ")");
    for (const word of words.filter(w => cjk.test(w))) {
        const param = bind(word);
        where.push("(instr(heading," + param + ")>0 OR instr(words," + param + ")>0)");
    }
    where.push("stamp BETWEEN " + bind(r.since) + " AND " + bind(r.now));
    where.push("(" + r.roots.map(root => "instr(url," + bind(root) + ")=1").join(" OR ") + ")");
    if (r.filetype) {
        // the path only, as search._of_type: ".org/" in the host matched every row and the lookup paged the table
        const path = "(lower(substr(url,instr(substr(url,9),'/')+8)) || '/')";
        where.push("(instr(" + path + "," + bind("." + r.filetype + "/") + ")>0 OR instr(" +
            path + "," + bind("/" + r.filetype + "/") + ")>0)");
    }
    const rank = phrase ? "fts_score(heading,words,?1)" : "0";
    const sql = "SELECT url,title,body,lang,stamp," + rank + " AS score FROM pages WHERE " +
        where.join(" AND ") + " ORDER BY score DESC,stamp DESC,url LIMIT " + bind(r.limit) + " OFFSET " + bind(r.offset);
    const rows = await db.prepare(sql).all(...values);
    return rows.map(({url, title, body, lang, stamp}) => [url, title, body, lang, stamp]);
}

async function main() {
    const request = JSON.parse(readFileSync(0, "utf8"));
    const db = await connect(request.path, { experimental: ["index_method"], timeout: 500,
        defaultQueryTimeout: 2500, fileMustExist: !request.url });
    try {
        const rows = await (request.url ? save(db, request) : lookup(db, request));
        process.stdout.write(JSON.stringify(rows));
    } finally {
        await db.close();
    }
}

// only handled errors use this channel. never forward node's own diagnostics.
main().catch(error => {
    // a truncated path cannot be redacted by the caller.
    const reason = String(error?.message ?? error);
    process.stdout.write("error:" + (reason.length <= 65536 ? reason : "worker message too long"));
    process.exitCode = 1;
});
