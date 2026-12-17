// A guest book served on port 80: entries in Postgres, a visit counter in Redis.
import { createServer } from 'node:http';
import pg from 'pg';
import { createClient } from 'redis';

const pool = new pg.Pool({ connectionString: process.env.DATABASE_URL });
const counter = createClient({ url: process.env.REDIS_URL });

const postgres = {
  async prepare() {
    await pool.query(
      'CREATE TABLE IF NOT EXISTS entries (id serial PRIMARY KEY, name text NOT NULL, message text NOT NULL)',
    );
  },
  async add(name, message) {
    await pool.query('INSERT INTO entries (name, message) VALUES ($1, $2)', [name, message]);
  },
  async all() {
    return (await pool.query('SELECT name, message FROM entries ORDER BY id')).rows;
  },
};

// Entries that a restart loses.
const memory = {
  entries: [],
  async prepare() {},
  async add(name, message) {
    this.entries.push({ name, message });
  },
  async all() {
    return this.entries;
  },
};

const store = postgres;
const port = 80;

const escape = (text) => text.replace(/[&<>"']/g, (character) => `&#${character.charCodeAt(0)};`);

async function page(response, status, visits, notice = '') {
  const entries = await store.all();
  const list = entries.map(({ name, message }) => `<li>${escape(name)}: ${escape(message)}</li>`).join('');
  response.writeHead(status, { 'Content-Type': 'text/html; charset=utf-8' });
  response.end(`<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Guest book</title>
<meta name="viewport" content="width=device-width, initial-scale=1"><link rel="icon" href="data:,">
<style>body { font: 18px/1.5 system-ui, sans-serif; max-width: 36rem; margin: 2rem auto; padding: 0 1rem }
label, input, button { display: block; font: inherit; width: 100%; box-sizing: border-box; margin-bottom: .75rem }
li { overflow-wrap: anywhere }</style></head>
<body><h1>Guest book</h1><p>Visits: ${visits}</p>${notice}
<form method="post" action="/"><label>Name <input name="name"></label><label>Message <input name="message"></label>
<button>Sign</button></form><h2>Entries</h2><ul>${list}</ul></body></html>`);
}

async function handle(request, response) {
  if (request.url !== '/') {
    response.writeHead(404, { 'Content-Type': 'text/plain' }).end('Not found');
  } else if (request.method === 'POST') {
    let body = '';
    for await (const chunk of request) body += chunk;
    const fields = new URLSearchParams(body);
    const [name, message] = ['name', 'message'].map((field) => (fields.get(field) ?? '').trim());
    if (!name || !message) {
      const notice = '<p role="alert">Enter your name and a message.</p>';
      await page(response, 400, (await counter.get('visits')) ?? 0, notice);
      return;
    }
    await store.add(name, message);
    response.writeHead(303, { Location: '/' }).end();
  } else {
    await page(response, 200, await counter.incr('visits'));
  }
}

await counter.connect();
await store.prepare();
createServer((request, response) => {
  handle(request, response).catch((error) => {
    console.error(error);
    response.writeHead(500, { 'Content-Type': 'text/plain' }).end('Server error');
  });
}).listen(port, () => console.log('Guest book is ready'));
