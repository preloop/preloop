import { chromium } from '@playwright/test';
const [path, out, ...ws] = process.argv.slice(2);
const b = await chromium.launch();
for (const w of ws.map(Number)) {
  const c = await b.newContext({ baseURL: 'http://127.0.0.1:4173', viewport: { width: w, height: w === 390 ? 844 : 900 }, colorScheme: 'dark' });
  const t = await (await c.request.post('/api/v1/auth/token/json', { data: { username: 'northwind-scale', password: 'synthetic-console-scale-password' } })).json();
  const h = { Authorization: 'Bearer ' + t.access_token };
  const me = await (await c.request.get('/api/v1/console/me', { headers: h })).json();
  await c.request.patch('/api/v1/console/me', { headers: h, data: { revision: me.revision, new_console: true } });
  const p = await c.newPage();
  await p.addInitScript((x) => { localStorage.setItem('accessToken', x); localStorage.setItem('theme', 'dark'); }, t.access_token);
  await p.goto(path); await p.waitForTimeout(3000);
  await p.screenshot({ path: `${out}-${w}.png` });
  await c.close();
}
await b.close();
