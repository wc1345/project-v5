// 真实模型 E2E 启动器：检查/拉起 MCP 8765 与 agent API 8787，再运行 Playwright 真实回归。
// 用法：cd web && npm run e2e:real
import { spawn } from 'node:child_process'
import net from 'node:net'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const webDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const root = path.resolve(webDir, '..')
const isWin = process.platform === 'win32'
const python = process.env.V5_PYTHON || path.join(root, '.venv', isWin ? 'Scripts' : 'bin', isWin ? 'python.exe' : 'python')
const apiUrl = process.env.V5_REAL_API_TARGET || 'http://127.0.0.1:8787'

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
  const child = spawn(python, finalArgs, { cwd: root, stdio: 'inherit', windowsHide: true })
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
  if (health?.ok && health?.llm_configured) {
    console.log('[e2e:real] 复用运行中的真实 API:', apiUrl)
    return
  }
  if (!(await portOpen(8765))) {
    launch('MCP 工具服务 8765', ['-m', 'agent.mcp_server'])
    for (let i = 0; i < 60; i += 1) {
      if (await portOpen(8765)) break
      await sleep(500)
    }
    if (!(await portOpen(8765))) {
      throw new Error('MCP 工具服务 8765 未能启动（检查 .venv 与 agent/mcp_server.py）')
    }
  }
  if (!health?.ok) {
    launch('Agent API 8787', ['-m', 'agent.server'])
  }
  for (let i = 0; i < 90; i += 1) {
    health = await apiHealth()
    if (health?.ok) break
    await sleep(500)
  }
  if (!health?.ok) throw new Error('Agent API 8787 未能启动')
  if (!health.llm_configured) throw new Error('项目根 .env 未配置 LLM_BASE / LLM_API_KEY，真实模型 E2E 无法运行')
  console.log(`[e2e:real] 真实 API 就绪：model=${health.llm_model} vector_ready=${health.vector_ready}`)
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
