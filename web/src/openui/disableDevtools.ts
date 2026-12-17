// OpenUI 在开发模式下会自动挂载 DevTools，并从 CDN 拉取 @openuidev/devtools。
// 本地演示环境不应依赖外网；在加载 OpenUI 运行时之前设置这个标记即可跳过自动挂载。
const flags = globalThis as Record<symbol, unknown>
flags[Symbol.for('openui.devtools.autoMount')] = true

export {}
