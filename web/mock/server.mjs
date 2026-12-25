import http from 'node:http'
import crypto from 'node:crypto'
import { USERS, buildResult, buildGraph, searchEntities } from './data.mjs'
import { composeOpenUI, splitOpenUIForStream } from '../shared/compose-openui.mjs'

const PORT = Number(process.env.V5_MOCK_PORT || 8787)
const sessions = new Map()

const CORS = {
  'Access-Control-Allow-Origin': '*',
  'Access-Control-Allow-Headers': 'Content-Type, Authorization',
  'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
}

function json(res, code, body) {
  const payload = JSON.stringify(body)
  res.writeHead(code, {
    'Content-Type': 'application/json; charset=utf-8',
    'Content-Length': Buffer.byteLength(payload),
    ...CORS,
  })
  res.end(payload)
}

function error(res, code, status, extra = {}) {
  json(res, status, { error: { code, message: code, ...extra } })
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    let raw = ''
    req.on('data', (chunk) => {
      raw += chunk
      if (raw.length > 2_000_000) {
        reject(new Error('请求体过大'))
        req.destroy()
      }
    })
    req.on('end', () => {
      try {
        resolve(raw ? JSON.parse(raw) : {})
      } catch {
        reject(new Error('JSON 格式错误'))
      }
    })
    req.on('error', reject)
  })
}

function currentUser(req) {
  const header = req.headers.authorization || ''
  const token = header.startsWith('Bearer ') ? header.slice(7) : ''
  return token ? sessions.get(token) : null
}

function requireUser(req, res) {
  const user = currentUser(req)
  if (!user) {
    json(res, 401, { error: { code: 'UNAUTHORIZED', message: '登录已失效' } })
    return null
  }
  return user
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

async function handleStream(req, res, user) {
  const body = await readBody(req)
  const question = String(body.question || '').trim()
  const requestId = `req-${Date.now()}-${crypto.randomBytes(2).toString('hex')}`

  res.writeHead(200, {
    'Content-Type': 'text/event-stream; charset=utf-8',
    'Cache-Control': 'no-cache, no-transform',
    Connection: 'keep-alive',
    'X-Accel-Buffering': 'no',
    ...CORS,
  })

  let closed = false
  res.on('close', () => {
    closed = true
  })
  const send = (event, payload) => {
    if (closed) return
    res.write(`event: ${event}\ndata: ${JSON.stringify(payload)}\n\n`)
  }

  if (!question) {
    send('error', { type: 'error', message: '问题不能为空', code: 'EMPTY_QUESTION' })
    send('done', { type: 'done', requestId })
    res.end()
    return
  }

  send('status', { type: 'status', label: '正在解析问题', detail: 'intent' })
  await sleep(180)
  send('status', { type: 'status', label: '正在检索并核对口径', detail: 'retrieval' })
  await sleep(260)

  try {
    const result = buildResult(question, user.apiRole || user.role, requestId)
    const withUi = body.ui !== false
    send('status', { type: 'status', label: '正在整理证据与呈现', detail: 'render' })
    await sleep(160)

    if (!withUi) {
      send('result', { type: 'result', result, ui: false })
      send('done', { type: 'done', requestId })
      res.end()
      return
    }

    const ui = composeOpenUI(result)
    send('result', { type: 'result', result, ui: true })
    await sleep(70)
    for (const part of splitOpenUIForStream(ui)) {
      if (closed) break
      send('ui', { type: 'ui', delta: part.delta, done: false })
      await sleep(45)
    }
    send('ui', { type: 'ui', delta: '', done: true })
    send('done', { type: 'done', requestId })
    res.end()
  } catch (err) {
    send('error', { type: 'error', message: err?.message || 'mock 查询失败', code: 'MOCK_ERROR' })
    send('done', { type: 'done', requestId })
    res.end()
  }
}

async function handle(req, res) {
  const url = new URL(req.url || '/', `http://${req.headers.host || '127.0.0.1'}`)
  const path = url.pathname

  if (req.method === 'OPTIONS') {
    res.writeHead(204, CORS)
    res.end()
    return
  }

  if (req.method === 'GET' && path === '/api/health') {
    return json(res, 200, { ok: true, service: 'v5-mock', time: new Date().toISOString() })
  }

  if (req.method === 'POST' && path === '/api/auth/login') {
    const body = await readBody(req)
    const username = String(body.username || '').trim()
    const password = String(body.password || '')
    // 真实企业 8 个岗位演示账号（脱敏）
    const REAL_MOCK = {
      dev_yu: { display: '余工程师', apiRole: 'rd' },
      ceo_jiang: { display: '蒋总', apiRole: 'boss' },
      tech_du: { display: '杜部长', apiRole: 'rd' },
      fin_hu: { display: '胡部长', apiRole: 'admin' },
      ops_wu: { display: '吴部长', apiRole: 'sales' },
      pm_xia: { display: '夏经理', apiRole: 'sales' },
      sci_hu: { display: '胡首席', apiRole: 'rd' },
      adv_tian: { display: '田顾问', apiRole: 'rd' },
    }
    // 模拟数据问答账号（兼容）
    const aliases = { demo_boss: 'boss', demo_sales: 'sales', demo_rd: 'rd', demo_hr: 'admin', sales_0096: 'sales' }
    const synthetics = {
      demo_boss: '孟霖（老板）',
      demo_sales: '朱洋（销售）',
      demo_hr: '钟亮（人事行政）',
      demo_rd: '研发演示',
    }
    let userObj = null
    if (password && REAL_MOCK[username]) {
      const meta = REAL_MOCK[username]
      userObj = {
        uid: username,
        username,
        display: meta.display,
        role: 'real',
        apiRole: meta.apiRole,
        roleLabel: '员工',
        domain: 'real',
      }
    } else if (password && synthetics[username]) {
      const demo = USERS[aliases[username]]
      if (demo) {
        userObj = {
          uid: username,
          username,
          display: synthetics[username],
          role: demo.role,
          apiRole: demo.role,
          roleLabel: demo.roleLabel,
          domain: 'synthetic',
        }
      }
    } else if (password) {
      const demo = USERS[username] || USERS[aliases[username] || '']
      if (demo) {
        userObj = {
          uid: username,
          username: username,
          display: demo.display,
          role: demo.role,
          apiRole: demo.role,
          roleLabel: demo.roleLabel,
          domain: 'synthetic',
        }
      }
    }
    if (!userObj) {
      return error(res, 'INVALID_CREDENTIALS', 401)
    }
    const token = `mock-${username}-${crypto.randomUUID()}`
    sessions.set(token, { ...userObj, password: undefined })
    return json(res, 200, { token, user: userObj })
  }

  if (req.method === 'GET' && path === '/api/auth/me') {
    const user = requireUser(req, res)
    if (!user) return
    return json(res, 200, {
      uid: user.uid,
      username: user.username,
      display: user.display,
      role: user.role,
      roleLabel: user.roleLabel,
      domain: user.domain,
    })
  }

  if (req.method === 'POST' && path === '/api/auth/logout') {
    const header = req.headers.authorization || ''
    const token = header.startsWith('Bearer ') ? header.slice(7) : ''
    if (token) sessions.delete(token)
    res.writeHead(204, CORS)
    return res.end()
  }

  const user = requireUser(req, res)
  if (!user) return

  if (req.method === 'POST' && path === '/api/agent/ask') {
    const body = await readBody(req)
    const question = String(body.question || '').trim()
    if (!question) return error(res, 'EMPTY_QUESTION', 400)
    const requestId = `req-${Date.now()}-${crypto.randomBytes(2).toString('hex')}`
    const apiRole = user.apiRole || user.role || 'sales'
    return json(res, 200, {
      ...buildResult(question, apiRole, requestId),
      requestId,
    })
  }

  if (req.method === 'POST' && path === '/api/agent/stream') {
    return handleStream(req, res, user)
  }

  if (req.method === 'GET' && path === '/api/graph/neighbors') {
    const focus = url.searchParams.get('focus') || '字节跳动'
    const rawDepth = url.searchParams.get('depth') || 'auto'
    const parsed = rawDepth === 'auto' ? 2 : Number(rawDepth)
    const depth = Number.isFinite(parsed) ? Math.max(1, Math.min(3, Math.round(parsed))) : 2
    return json(res, 200, buildGraph(focus, depth))
  }

  if (req.method === 'GET' && path === '/api/graph/search') {
    const q = url.searchParams.get('q') || ''
    return json(res, 200, { items: searchEntities(q) })
  }

  return error(res, 'NOT_FOUND', 404)
}

const server = http.createServer((req, res) => {
  const started = Date.now()
  handle(req, res)
    .catch((err) => {
      if (!res.headersSent) {
        json(res, 500, { error: { code: 'INTERNAL_ERROR', message: err?.message || '服务异常' } })
      } else {
        res.end()
      }
    })
    .finally(() => {
      if (process.env.V5_MOCK_LOG !== '0') {
        console.log(`${req.method} ${req.url} → ${res.statusCode} ${Date.now() - started}ms`)
      }
    })
})

server.listen(PORT, '127.0.0.1', () => {
  console.log(`V5 mock API: http://127.0.0.1:${PORT}`)
  console.log('演示账号：boss / sales / rd / admin，密码任意非空')
})
