// 真实模型 E2E 启动器：检查/拉起 MCP 8771 与 experience API 8787，再运行 Playwright 真实回归。
// 用法：cd web && npm run e2e:real
import { spawn } from 'node:child_process'
import { readFileSync } from 'node:fs'
import net from 'node:net'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const webDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const root = path.resolve(webDir, '..')
const isWin = process.platform === 'win32'
const python = process.env.V5_PYTHON || path.join(root, '.venv', isWin ? 'Scripts' : 'bin', isWin ? 'python.exe' : 'python')
const apiUrl = process.env.V5_REAL_API_TARGET || 'http://127.0.0.1:8787'

function loadDotEnv() {
  try {
    const text = readFileSync(path.join(root, '.env'), 'utf-8')
    const out = {}
    for (const raw of text.split(/\r?\n/)) {
      const line = raw.trim()
      if (!line || line.startsWith('#') || !line.includes('=')) continue
      const i = line.indexOf('=')
      out[line.slice(0, i).trim()] = line.slice(i + 1).trim().replace(/^["']|["']$/g, '')
    }
    return out
  } catch {
    return {}
  }
}
const dotenv = loadDotEnv()

const started = []

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

async function portOpen(port, host = '127.0.0.1', timeout = 800) {
  return new Promise((resolve) => {
    const socket = net.connect({ port, host })
    const done = (ok) => {
      socket.destroy()
      resolve(ok)
    }
    socket.setTimeout(timeout)
    socket.once('connect', () => done(true))
    socket.once('timeout', () => done(false))
    socket.once('error', () => done(false))
  })
}

async function apiHealth() {
  try {
    const res = await fetch(`${apiUrl}/api/health`, { signal: AbortSignal.timeout(3000) })
    if (!res.ok) return null
    return await res.json()
  } catch {
    return null
  }
}

function launch(label, args) {
  const finalArgs = ['-X', 'utf8', '-u', ...args]
  console.log(`[e2e:real] 启动 ${label}: ${python} ${finalArgs.join(' ')}`)
  const child = spawn(python, finalArgs, { cwd: root, stdio: 'inherit', windowsHide: true, env: { ...process.env, ...dotenv } })
  child.once('exit', (code) => {
    if (code && !stopping) console.error(`[e2e:real] ${label} 退出，代码 ${code}`)
  })
  started.push(child)
  return child
}

let stopping = false
function cleanup() {
  if (stopping) return
  stopping = true
  for (const child of started) {
    try {
      child.kill()
    } catch {
      /* ignore */
    }
  }
}
process.on('exit', cleanup)
process.on('SIGINT', () => {
  cleanup()
  process.exit(130)
})
process.on('SIGTERM', () => {
  cleanup()
  process.exit(143)
})

async function ensureServices() {
  let health = await apiHealth()
  if (health?.ok) {
    console.log('[e2e:real] 复用运行中的真实 API:', apiUrl)
    return
  }
  if (!(await portOpen(8771))) {
    launch('MCP 工具服务 8771', ['tools/mcp_server_v5.py'])
    for (let i = 0; i < 60; i += 1) {
      if (await portOpen(8771)) break
      await sleep(500)
    }
    if (!(await portOpen(8771))) {
      throw new Error('MCP 工具服务 8771 未能启动（检查 .venv 与 tools/mcp_server_v5.py）')
    }
  }
  if (!health?.ok) {
    launch('Experience API 8787', ['-m', 'experience.server'])
  }
  for (let i = 0; i < 90; i += 1) {
    health = await apiHealth()
    if (health?.ok) break
    await sleep(500)
  }
  if (!health?.ok) throw new Error('Experience API 8787 未能启动（检查 root .env 的 V5_* 配置与 5432 PG）')
  console.log('[e2e:real] 真实 API 就绪：deps=' + JSON.stringify(health.deps || {}))
}

async function main() {
  await ensureServices()
  const args = ['playwright', 'test', '-c', 'playwright.real.config.ts', ...process.argv.slice(2)]
  const runner = spawn(isWin ? 'npx.cmd' : 'npx', args, {
    cwd: webDir,
    stdio: 'inherit',
    shell: isWin,
    env: {
      ...process.env,
      ...dotenv,
      V5_REAL_API_TARGET: apiUrl,
      V5_REAL_WEB_PORT: process.env.V5_REAL_WEB_PORT || '5175',
    },
  })
  const code = await new Promise((resolve) => runner.once('exit', (value) => resolve(value ?? 1)))
  cleanup()
  process.exit(code)
}

main().catch((error) => {
  console.error('[e2e:real] 失败:', error?.message || error)
  cleanup()
  process.exit(1)
})
