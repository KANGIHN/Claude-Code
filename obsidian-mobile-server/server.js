const http = require('http');
const fs = require('fs');
const path = require('path');
const url = require('url');

const PORT = process.env.PORT || 3000;
const VAULT_PATH = process.env.VAULT_PATH || path.join(process.env.HOME || '/home/user', 'obsidian-vault');

// Ensure vault directory exists
if (!fs.existsSync(VAULT_PATH)) {
  fs.mkdirSync(VAULT_PATH, { recursive: true });
  console.log(`Created vault directory: ${VAULT_PATH}`);
}

function resolveSafePath(relativePath) {
  const normalized = path.normalize(relativePath || '');
  const fullPath = path.join(VAULT_PATH, normalized);
  // Prevent path traversal
  if (!fullPath.startsWith(VAULT_PATH)) {
    return null;
  }
  return fullPath;
}

function readDirRecursive(dirPath, relativeTo) {
  const entries = fs.readdirSync(dirPath, { withFileTypes: true });
  return entries.map(entry => {
    const relPath = path.relative(relativeTo, path.join(dirPath, entry.name));
    return {
      name: entry.name,
      path: relPath,
      isDirectory: entry.isDirectory(),
      ...(entry.isFile() && { size: fs.statSync(path.join(dirPath, entry.name)).size }),
      modified: fs.statSync(path.join(dirPath, entry.name)).mtime.toISOString(),
    };
  }).sort((a, b) => {
    if (a.isDirectory !== b.isDirectory) return a.isDirectory ? -1 : 1;
    return a.name.localeCompare(b.name);
  });
}

function sendJSON(res, status, data) {
  res.writeHead(status, { 'Content-Type': 'application/json', 'Access-Control-Allow-Origin': '*' });
  res.end(JSON.stringify(data));
}

function serveHTML(res) {
  const htmlPath = path.join(__dirname, 'index.html');
  const html = fs.readFileSync(htmlPath, 'utf8');
  res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
  res.end(html);
}

const server = http.createServer((req, res) => {
  const parsed = url.parse(req.url, true);
  const pathname = parsed.pathname;
  const query = parsed.query;

  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Access-Control-Allow-Methods', 'GET, POST, PUT, DELETE, OPTIONS');
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type');

  if (req.method === 'OPTIONS') {
    res.writeHead(204);
    res.end();
    return;
  }

  // Serve main UI
  if (pathname === '/' && req.method === 'GET') {
    return serveHTML(res);
  }

  // API: List directory
  if (pathname === '/api/list' && req.method === 'GET') {
    const dirPath = resolveSafePath(query.path || '');
    if (!dirPath) return sendJSON(res, 400, { error: 'Invalid path' });
    if (!fs.existsSync(dirPath) || !fs.statSync(dirPath).isDirectory()) {
      return sendJSON(res, 404, { error: 'Directory not found' });
    }
    try {
      const items = readDirRecursive(dirPath, VAULT_PATH);
      return sendJSON(res, 200, { items, currentPath: query.path || '' });
    } catch (e) {
      return sendJSON(res, 500, { error: e.message });
    }
  }

  // API: Read file
  if (pathname === '/api/file' && req.method === 'GET') {
    const filePath = resolveSafePath(query.path);
    if (!filePath) return sendJSON(res, 400, { error: 'Invalid path' });
    if (!fs.existsSync(filePath) || !fs.statSync(filePath).isFile()) {
      return sendJSON(res, 404, { error: 'File not found' });
    }
    try {
      const content = fs.readFileSync(filePath, 'utf8');
      return sendJSON(res, 200, { content, path: query.path });
    } catch (e) {
      return sendJSON(res, 500, { error: e.message });
    }
  }

  // API: Write/Create file
  if (pathname === '/api/file' && req.method === 'POST') {
    let body = '';
    req.on('data', chunk => body += chunk);
    req.on('end', () => {
      try {
        const { filePath: relPath, content } = JSON.parse(body);
        const fullPath = resolveSafePath(relPath);
        if (!fullPath) return sendJSON(res, 400, { error: 'Invalid path' });
        fs.mkdirSync(path.dirname(fullPath), { recursive: true });
        fs.writeFileSync(fullPath, content, 'utf8');
        return sendJSON(res, 200, { success: true, path: relPath });
      } catch (e) {
        return sendJSON(res, 500, { error: e.message });
      }
    });
    return;
  }

  // API: Create directory
  if (pathname === '/api/mkdir' && req.method === 'POST') {
    let body = '';
    req.on('data', chunk => body += chunk);
    req.on('end', () => {
      try {
        const { dirPath: relPath } = JSON.parse(body);
        const fullPath = resolveSafePath(relPath);
        if (!fullPath) return sendJSON(res, 400, { error: 'Invalid path' });
        fs.mkdirSync(fullPath, { recursive: true });
        return sendJSON(res, 200, { success: true, path: relPath });
      } catch (e) {
        return sendJSON(res, 500, { error: e.message });
      }
    });
    return;
  }

  // API: Rename/Move
  if (pathname === '/api/rename' && req.method === 'POST') {
    let body = '';
    req.on('data', chunk => body += chunk);
    req.on('end', () => {
      try {
        const { oldPath, newPath } = JSON.parse(body);
        const fullOld = resolveSafePath(oldPath);
        const fullNew = resolveSafePath(newPath);
        if (!fullOld || !fullNew) return sendJSON(res, 400, { error: 'Invalid path' });
        fs.renameSync(fullOld, fullNew);
        return sendJSON(res, 200, { success: true });
      } catch (e) {
        return sendJSON(res, 500, { error: e.message });
      }
    });
    return;
  }

  // API: Delete file or folder
  if (pathname === '/api/delete' && req.method === 'DELETE') {
    const targetPath = resolveSafePath(query.path);
    if (!targetPath) return sendJSON(res, 400, { error: 'Invalid path' });
    if (!fs.existsSync(targetPath)) return sendJSON(res, 404, { error: 'Not found' });
    try {
      fs.rmSync(targetPath, { recursive: true, force: true });
      return sendJSON(res, 200, { success: true });
    } catch (e) {
      return sendJSON(res, 500, { error: e.message });
    }
  }

  res.writeHead(404, { 'Content-Type': 'text/plain' });
  res.end('Not found');
});

server.listen(PORT, '0.0.0.0', () => {
  console.log(`Obsidian Mobile File Manager running at http://0.0.0.0:${PORT}`);
  console.log(`Vault path: ${VAULT_PATH}`);
  console.log(`Access from mobile: http://<your-ip>:${PORT}`);
});
