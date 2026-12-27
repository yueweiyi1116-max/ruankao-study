// 端到端测试共享配置：所有路径 / 端口 / 浏览器均可通过环境变量覆盖。
// 本文件只依赖 Node 标准库，可被 17 个 .mjs 脚本直接 import。
import { existsSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

/** 仓库根目录（默认取 .e2e 的上一级，可用 STUDY_ROOT 覆盖）。 */
export const ROOT = path.resolve(process.env.STUDY_ROOT || path.resolve(__dirname, '..'));
/** 被测服务地址，不带结尾斜杠。 */
export const BASE = (process.env.STUDY_BASE_URL || 'http://127.0.0.1:8765').replace(/\/+$/, '');
export const E2E_DIR = __dirname;
/** 默认数据库路径（测试注入 STUDY_DB_PATH 后指向隔离临时库）。 */
export const DB_PATH = process.env.STUDY_DB_PATH || path.join(ROOT, 'data', 'study.db');
/** 临时浏览器 profile 根目录；每个脚本会拿到互不冲突的子目录。 */
export const PROFILES_DIR =
  process.env.E2E_PROFILES_DIR || path.join(os.tmpdir(), 'ruankao-e2e-profiles');
/** 截图输出目录；默认写到系统临时目录，避免污染仓库。 */
export const SHOTS_DIR = process.env.E2E_SHOTS_DIR || path.join(os.tmpdir(), 'ruankao-e2e-shots');

function firstExisting(candidates) {
  for (const candidate of candidates) {
    if (candidate && existsSync(candidate)) return candidate;
  }
  return null;
}

function detectBrowser() {
  const fromEnv = process.env.E2E_BROWSER;
  if (fromEnv) {
    if (!existsSync(fromEnv)) {
      throw new Error(`E2E_BROWSER 指向的浏览器不存在：${fromEnv}`);
    }
    return fromEnv;
  }

  const candidates = [];
  if (process.platform === 'win32') {
    const programFiles = process.env['ProgramFiles'] || 'C:\\Program Files';
    const programFilesX86 = process.env['ProgramFiles(x86)'] || 'C:\\Program Files (x86)';
    const localAppData = process.env['LOCALAPPDATA'] || '';
    candidates.push(
      path.join(programFilesX86, 'Microsoft', 'Edge', 'Application', 'msedge.exe'),
      path.join(programFiles, 'Microsoft', 'Edge', 'Application', 'msedge.exe'),
      path.join(localAppData, 'Microsoft', 'Edge', 'Application', 'msedge.exe'),
      path.join(programFiles, 'Google', 'Chrome', 'Application', 'chrome.exe'),
      path.join(programFilesX86, 'Google', 'Chrome', 'Application', 'chrome.exe'),
      path.join(localAppData, 'Google', 'Chrome', 'Application', 'chrome.exe'),
    );
  } else if (process.platform === 'darwin') {
    candidates.push(
      '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',
      '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
      '/Applications/Chromium.app/Contents/MacOS/Chromium',
    );
  } else {
    candidates.push(
      '/usr/bin/microsoft-edge',
      '/usr/bin/microsoft-edge-stable',
      '/usr/bin/google-chrome',
      '/usr/bin/google-chrome-stable',
      '/usr/bin/chromium',
      '/usr/bin/chromium-browser',
      '/snap/bin/chromium',
    );
  }
  return firstExisting(candidates) || firstExisting(
    (process.env.PATH || '').split(path.delimiter).map((dir) =>
      path.join(dir, process.platform === 'win32' ? 'msedge.exe' : 'microsoft-edge')),
  );
}

/** 浏览器可执行文件：E2E_BROWSER 优先，其次探测常见 Edge / Chrome / Chromium 路径。 */
export const BROWSER = detectBrowser();

/** 返回一个本次进程独占、位于临时目录下的 profile 目录（调用方负责结束时清理）。 */
export function profileDir(name = 'e2e') {
  const safe = String(name).replace(/[^a-zA-Z0-9._-]/g, '-');
  return path.join(PROFILES_DIR, `${safe}-${process.pid}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`);
}

/**
 * 为脚本选择 CDP 调试端口：显式 STUDY_CDP_PORT 优先；否则以脚本默认端口为基准，
 * 被占用时向后探测空闲端口，避免并发或多轮运行互相冲突。
 */
export async function cdpPort(preferred = 9333) {
  const requested = Number(process.env.STUDY_CDP_PORT || preferred);
  const net = await import('node:net');
  const tryListen = (port) => new Promise((resolve) => {
    const server = net.createServer();
    server.once('error', () => resolve(false));
    server.once('listening', () => server.close(() => resolve(true)));
    server.listen(port, '127.0.0.1');
  });
  for (let port = requested; port < requested + 40; port++) {
    if (await tryListen(port)) return port;
  }
  throw new Error(`找不到可用的 CDP 调试端口（起点 ${requested}）`);
}

/** 确保浏览器存在，否则给出可操作的报错。 */
export function requireBrowser() {
  if (!BROWSER) {
    throw new Error(
      '未找到可用的 Chromium 内核浏览器（Edge/Chrome/Chromium）。请设置 E2E_BROWSER 指向浏览器可执行文件。',
    );
  }
  return BROWSER;
}
