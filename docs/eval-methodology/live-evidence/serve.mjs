#!/usr/bin/env node
// 本地轮次服务器：把每轮 source.txt 以 text/html 形式服务到 index.html 路径，
// 其余文件（main.js / styles.css / 贴图等）按静态资源返回。
// 用法：node serve.mjs [端口，默认 8765] [games 根目录，默认 ./games]
// 例：node serve.mjs 8765 /path/to/games
//   → http://127.0.0.1:8765/games/<题>/<模型>/<轮>/index.html
import { createServer } from 'node:http';
import { readFile, stat } from 'node:fs/promises';
import { extname, isAbsolute, join, normalize, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

const PORT = Number(process.argv[2]) || 8765;
const argRoot = process.argv[3];
const ROOT = resolve(argRoot && argRoot !== '' ? (isAbsolute(argRoot) ? argRoot : join(process.cwd(), argRoot)) : join(fileURLToPath(new URL('.', import.meta.url)), 'games'));

const MIME = {
  '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8', '.txt': 'text/plain; charset=utf-8',
  '.glb': 'model/gltf-binary', '.gltf': 'model/gltf+json', '.bin': 'application/octet-stream',
  '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.png': 'image/png',
  '.webp': 'image/webp', '.svg': 'image/svg+xml', '.ico': 'image/x-icon',
  '.ktx2': 'image/ktx2', '.mp3': 'audio/mpeg', '.ogg': 'audio/ogg',
  '.wav': 'audio/wav', '.woff': 'font/woff', '.woff2': 'font/woff2',
};

const server = createServer(async (req, res) => {
  try {
    const url = new URL(req.url, `http://${req.headers.host}`);
    let pathname = decodeURIComponent(url.pathname);
    if (pathname.endsWith('/')) pathname += 'index.html';
    const clean = normalize(pathname).replace(/^\/+/, '').replace(/^games\//, '').replace(/^(\.\.[/\\])+/, '');
    const filePath = join(ROOT, clean);
    if (!filePath.startsWith(ROOT + sep) && filePath !== ROOT) {
      res.writeHead(403).end('Forbidden'); return;
    }
    let target = filePath;
    let forceType = null;
    // 关键：index.html → 返回同目录 source.txt（真实游戏源码），按 HTML 渲染
    if (clean.endsWith('/index.html')) {
      const sibling = join(filePath, '..', 'source.txt');
      try { await stat(sibling); target = sibling; forceType = 'text/html; charset=utf-8'; } catch {}
    }
    const body = await readFile(target);
    res.writeHead(200, {
      'Content-Type': forceType || MIME[extname(target).toLowerCase()] || 'application/octet-stream',
      'Cache-Control': 'no-store',
    });
    res.end(body);
  } catch (err) {
    res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' });
    res.end(`404: ${req.url}`);
  }
});

server.listen(PORT, () => {
  console.log(`游戏试玩服务已启动: http://127.0.0.1:${PORT}/`);
  console.log(`games 根目录: ${ROOT}`);
  console.log(`示例: http://127.0.0.1:${PORT}/games/<题>/<模型>/<轮>/index.html`);
});
