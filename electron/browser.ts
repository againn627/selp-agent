import { BrowserWindow, View, WebContentsView, ipcMain, nativeImage, type NativeImage, type Rectangle, type WebContents } from 'electron'
import WebSocket from 'ws'
import { randomUUID, createHash } from 'crypto'
import { DESKTOP_VIEWPORT, previewScale, type BrowserPreviewLayout, type ViewportSize } from '../shared/browserViewport'
import { resolve } from 'path'
import type { PreviewPanGesture } from '../shared/previewPan'

interface Tab {
  id: string
  projectId: string
  sessionId: string
  view: WebContentsView
  renderHost?: BrowserWindow
  inRenderHost?: boolean
  snapshotId?: string
  observeToken?: string
  observation?: { revision: number; url: string; text: string; elements: Map<string, string> }
  screenshotId?: string
  screenshotState?: string
  viewport: ViewportSize
  previewLayout?: BrowserPreviewLayout
  viewportRevision: number
  appliedMetrics?: string
  viewportTask?: Promise<void>
  inputLocked?: boolean
  viewBounds?: Rectangle
  // 元素编号 -> tag/role/type/label 指纹，用于过期后确认仍是同一个元素
  elements?: Map<string, string>
}

// Electron 34 的 input-event 保留 Chromium 原始修饰位：kFromDebugger = 1 << 23。
// 必须按来源区分，不能用时间窗口屏蔽真实用户输入。升级 Electron 时需验证此字段。
const INPUT_FROM_DEBUGGER = 1 << 23

function sameBounds(a: Rectangle | null | undefined, b: Rectangle | null | undefined) {
  return a === b || !!a && !!b && a.x === b.x && a.y === b.y && a.width === b.width && a.height === b.height
}

const WORLD = 999
// 不同范围/模式的观察共用同一份元素索引，编号按页面 DOM 顺序稳定分配；
// 只把选中的子集返回给模型，避免侧边栏/广告占满 300 个名额或灌入整页正文。
const observerScript = (options: { mode: string; selector?: string; maxChars: number; maxElements: number }) => `(() => {
  const opts = ${JSON.stringify(options)};
  const visible = e => { const r=e.getBoundingClientRect(); const s=getComputedStyle(e); return r.width>0 && r.height>0 && s.visibility!=='hidden' && s.display!=='none' };
  const all = [...document.querySelectorAll('a,button,input,textarea,select,[role="button"],[role="link"],[contenteditable="true"]')].filter(visible);
  const root = opts.selector ? document.querySelector(opts.selector) : null;
  if (opts.selector && !root) return {error:'找不到选择器对应的页面区域：'+opts.selector};
  const interactive = e => !e.hasAttribute('disabled') && e.getAttribute('aria-disabled') !== 'true';
  const inScope = e => !root || root === e || root.contains(e);
  const chosen = opts.mode === 'text' ? [] : all.filter(inScope).filter(opts.mode === 'interactive' ? interactive : () => true).slice(0, opts.maxElements);
  const old = window.__selp;
  old?.observer?.disconnect();
  // 用上一份元素索引对齐编号，同一元素在切换 read 范围/模式后仍是同一个 eN。
  const byElement = new Map((old?.list || []).map((e, i) => [e, (old?.ids || [])[i] || 'e' + i]));
  const used = new Set();
  const assigned = [];
  let cursor = 0;
  for (const e of chosen) {
    let id = byElement.get(e);
    if (!id || used.has(id)) {
      while (used.has('e' + cursor)) cursor++;
      id = 'e' + cursor++;
    }
    used.add(id);
    assigned.push([id, e]);
  }
  const state = {list: chosen, ids: assigned.map(([id]) => id), revision: 0};
  state.observer = new MutationObserver(() => state.revision++);
  state.observer.observe(document.documentElement,{childList:true,subtree:true,characterData:true,attributes:true});
  window.__selp = state;
  const text = opts.mode === 'interactive' ? '' : (root?.innerText || document.body?.innerText || '').slice(0, opts.maxChars);
  return {url:location.href,title:document.title,text,
    frames:[...document.querySelectorAll('iframe')].map(f=>({src:f.src,title:f.title})),
    elements:assigned.map(([id,e])=>({element_id:id,tag:e.tagName.toLowerCase(),
      role:e.getAttribute('role'),type:e.getAttribute('type'),
      label:(e.getAttribute('aria-label')||e.labels?.[0]?.innerText||e.getAttribute('placeholder')||e.innerText||e.getAttribute('name')||'').slice(0,200),
      value:e.type==='password'?undefined:e.value?.slice(0,300)}))};
})()`

export class BrowserService {
  private tabs = new Map<string, Tab>()
  private activeId = ''
  private bounds: Rectangle | null = null
  private socket?: WebSocket
  private reconnect?: ReturnType<typeof setTimeout>
  // 按会话分队列：同一会话的命令保持串行（顺序执行），不同会话并行，
  // 各自操作自己的标签集合，互不等待。取代原来的全局单队列。
  private queues = new Map<string, Promise<unknown>>()
  private generation = 0
  private controlRevisions = new Map<string, number>()
  // 暂停只对发起接管的那个会话生效：* 表示没有归属会话（面板里没有标签时点的接管）。
  // 之前用全局布尔，一个会话点了停止或接管，别的会话的浏览器工具就再也起不来。
  private pausedSession = ''
  // 正在使用浏览器的会话；一个会话一个标签集合，互不影响。
  private activeSessions = new Set<string>()
  private disposed = false
  private status = ''
  // 原生页面保持完整渲染，父 View 只裁剪用户预览，不能缩小鼠标命中范围。
  private preview = new View()
  private layoutDeferred = false

  constructor(private window: BrowserWindow, private backendUrl: string, private token: string) {
    this.preview.setBorderRadius(0)
    window.contentView.addChildView(this.preview)
    this.connect()
    window.on('closed', () => this.dispose())
    window.webContents.on('did-start-navigation', (_event, _url, _inPlace, mainFrame) => {
      if (mainFrame) this.layout(null)
    })
    const updateLayout = () => { if (!this.disposed) this.layout(this.bounds) }
    window.on('show', updateLayout)
    window.on('hide', updateLayout)
    window.on('minimize', updateLayout)
    window.on('restore', updateLayout)
  }

  state() {
    return { tabs: [...this.tabs.values()].map(t => ({ id: t.id, projectId: t.projectId, sessionId: t.sessionId,
      url: t.view.webContents.getURL(), title: t.view.webContents.getTitle() || '新标签',
      back: t.view.webContents.navigationHistory.canGoBack(), forward: t.view.webContents.navigationHistory.canGoForward() })),
      activeId: this.activeId, paused: !!this.pausedSession, pausedSession: this.pausedSession,
      activeSessions: [...this.activeSessions], status: this.status }
  }

  private publish() {
    if (!this.disposed) this.window.webContents.send('browser:state', this.state())
  }

  pan(sender: WebContents, gesture: PreviewPanGesture) {
    const tab = this.tabs.get(this.activeId)
    if (!this.bounds || !tab || tab.inRenderHost || tab.view.webContents !== sender ||
      !gesture || !['start', 'move', 'end'].includes(gesture.phase) || ![gesture.x, gesture.y].every(Number.isFinite)) return
    this.window.webContents.send('browser:pan', { tabId: tab.id, gesture })
  }

  private syncPanState(tab: Tab) {
    const scale = this.previewScale(tab)
    const bounds = !tab.inRenderHost && tab.id === this.activeId ? this.bounds : null
    tab.view.webContents.send('browser:pan-state', {
      outsideX: !!bounds && tab.viewport.width * scale > bounds.width + 1,
      outsideY: !!bounds && tab.viewport.height * scale > bounds.height + 1,
      scale,
    })
  }

  layout(bounds: Rectangle | null, tabId?: string, preview?: BrowserPreviewLayout) {
    if (this.disposed) return
    const next = bounds && bounds.width > 0 && bounds.height > 0 ? {
      x: Math.max(0, Math.round(bounds.x)), y: Math.max(0, Math.round(bounds.y)),
      width: Math.max(1, Math.round(bounds.width)), height: Math.max(1, Math.round(bounds.height)),
    } : null
    const boundsChanged = !sameBounds(this.bounds, next)
    const previousId = this.activeId
    this.bounds = next
    if (tabId && this.tabs.has(tabId)) this.activeId = tabId
    const selected = this.tabs.get(this.activeId)
    let viewportChanged = false
    if (selected && preview && next) {
      const { width, height } = preview.viewport
      if (!Number.isFinite(width) || !Number.isFinite(height) || width < 1 || height < 1 || width > 8192 || height > 8192) throw new Error('页面尺寸无效')
      if (!Number.isFinite(preview.scale) || preview.scale <= 0 || preview.scale > 8 ||
        !preview.offset || ![preview.offset.x, preview.offset.y].every(value => Number.isFinite(value) && value >= 0)) throw new Error('页面缩放无效')
      const viewport = { width: Math.round(width), height: Math.round(height) }
      selected.previewLayout = { viewport, scale: preview.scale, offset: { ...preview.offset } }
      viewportChanged = selected.viewport.width !== viewport.width || selected.viewport.height !== viewport.height
      if (viewportChanged) {
        selected.viewport = viewport
        ++selected.viewportRevision
        selected.snapshotId = undefined
        selected.observeToken = undefined
        selected.observation = undefined
        selected.screenshotId = undefined
      }
    }
    if (!this.layoutDeferred && selected && this.bounds && !boundsChanged && !viewportChanged && previousId === this.activeId && !selected.inRenderHost &&
      this.window.isVisible() && !this.window.isMinimized()) {
      if (!selected.inputLocked) {
        this.positionPreview(selected)
        void this.applyViewport(selected).catch(() => undefined)
      } else this.layoutDeferred = true
      return
    }
    if (this.bounds && boundsChanged) this.preview.setBounds(this.bounds)
    this.preview.setVisible(!!this.bounds)
    this.layoutDeferred = false
    for (const tab of this.tabs.values()) {
      // Only the short locate/press/release operation defers native layout.
      // The panel itself keeps following the pointer and retains the latest size.
      if (tab.inputLocked) { this.layoutDeferred = true; continue }
      const visible = !!this.bounds && tab.id === this.activeId && this.window.isVisible() && !this.window.isMinimized()
      // 隐藏 WebContentsView 会停止合成。后台沿用同一个页面，放入透明、无输入的渲染宿主。
      if (!visible && !tab.renderHost) {
        tab.renderHost = new BrowserWindow({
          width: DESKTOP_VIEWPORT.width, height: DESKTOP_VIEWPORT.height,
          useContentSize: true, show: false, frame: false, opacity: 0,
          skipTaskbar: true, focusable: false,
        })
        tab.renderHost.setIgnoreMouseEvents(true)
      }
      if (visible && tab.inRenderHost) {
        tab.renderHost!.contentView.removeChildView(tab.view)
        this.preview.addChildView(tab.view)
        tab.inRenderHost = false
        tab.renderHost!.hide()
      } else if (!visible && !tab.inRenderHost) {
        this.preview.removeChildView(tab.view)
        tab.renderHost!.contentView.addChildView(tab.view)
        tab.inRenderHost = true
      }
      this.positionPreview(tab, visible)
      tab.view.setVisible(true)
      if (!visible && !tab.renderHost!.isVisible()) tab.renderHost!.showInactive()
      // 合并高频尺寸更新；工具执行前会等待最新一次指标生效。
      void this.applyViewport(tab).catch(() => undefined)
    }
  }

  private positionPreview(tab: Tab, visible = true) {
    const scale = visible ? this.previewScale(tab) : 1
    const viewport = this.viewportFor(tab)
    const width = Math.round(viewport.width * scale)
    const height = Math.round(viewport.height * scale)
    const bounds = visible ? {
      x: Math.max(0, Math.floor((this.bounds!.width - width) / 2)) - Math.round(tab.previewLayout?.offset.x || 0),
      y: Math.max(0, Math.floor((this.bounds!.height - height) / 2)) - Math.round(tab.previewLayout?.offset.y || 0),
      width, height,
    } : { x: 0, y: 0, ...viewport }
    if (!sameBounds(tab.viewBounds, bounds)) {
      tab.view.setBounds(bounds)
      tab.viewBounds = bounds
    }
    this.syncPanState(tab)
  }

  private url(raw: string) {
    const url = new URL(raw)
    if (!['http:', 'https:', 'about:'].includes(url.protocol) || url.protocol === 'about:' && raw !== 'about:blank') throw new Error('只支持 HTTP 或 HTTPS 网页')
    return url.href
  }

  private create(projectId: string, sessionId: string) {
    const partition = `persist:browser-${createHash('sha256').update(projectId).digest('hex').slice(0,24)}`
    const view = new WebContentsView({ webPreferences: { partition, preload: resolve(__dirname, 'browser-preload.js'), sandbox: true, contextIsolation: true, nodeIntegration: false, webSecurity: true } })
    const contents = view.webContents
    const tab: Tab = { id: randomUUID(), projectId, sessionId, view, viewport:{...DESKTOP_VIEWPORT},viewportRevision:0 }
    this.tabs.set(tab.id, tab)
    this.preview.addChildView(view)
    // 面板没在显示时新标签直接接前台；面板正在看别的标签时不抢，
    // 否则并行会话会互相把对方挤下去。
    if (!this.bounds) this.activeId = tab.id
    view.setVisible(false)
    // Ctrl+滚轮由 Electron 接收，React 宿主收不到原生网页内的 DOM 事件。
    contents.on('zoom-changed', (_event, direction) => {
      if (!this.bounds || tab.inRenderHost || tab.id !== this.activeId) return
      this.window.webContents.send('browser:zoom', { tabId: tab.id, direction })
    })
    contents.on('before-input-event', (event, input) => {
      if (!this.bounds || tab.inRenderHost || tab.id !== this.activeId || input.type !== 'keyDown' || !input.control || input.key !== '1') return
      event.preventDefault()
      this.window.webContents.send('browser:zoom', { tabId: tab.id, direction: 'reset' })
    })
    contents.on('dom-ready', () => this.syncPanState(tab))
    contents.on('input-event', (_event, input) => {
      const modifiers = (input as typeof input & { _modifiers?: number })._modifiers || 0
      if (modifiers & INPUT_FROM_DEBUGGER) return
      // 鼠标经过、预览平移不接管。
      if (tab.inRenderHost || tab.id !== this.activeId || this.heldByUser(tab.sessionId)) return
      if (['mouseDown', 'mouseWheel', 'rawKeyDown', 'keyDown', 'touchStart', 'gestureScrollBegin'].includes(input.type)) {
        this.control('takeover', tab.sessionId)
      }
    })
    // 后台标签默认被节流到 1/10 速度，倒计时类页面会看起来卡住。
    contents.setBackgroundThrottling(false)
    contents.session.setPermissionRequestHandler((_wc, _permission, callback) => callback(false))
    contents.session.setPermissionCheckHandler(() => false)
    contents.setWindowOpenHandler(({ url }) => {
      if (/^https?:\/\//i.test(url)) {
        const popup = this.create(projectId, sessionId)
        void popup.view.webContents.loadURL(url).catch(() => undefined)
        this.publish()
      }
      return { action: 'deny' }
    })
    contents.on('will-navigate', (event, url) => { if (!/^https?:\/\//i.test(url)) event.preventDefault() })
    contents.on('did-start-navigation', () => {
      tab.snapshotId = undefined
      tab.observeToken = undefined
      tab.observation = undefined
      tab.screenshotId = undefined
      tab.appliedMetrics = undefined
    })
    contents.on('did-navigate', () => this.publish())
    contents.on('did-navigate-in-page', () => this.publish())
    contents.on('page-title-updated', () => this.publish())
    contents.on('did-stop-loading', () => this.publish())
    contents.on('did-fail-load', (_event, code, description, _url, mainFrame) => {
      if (mainFrame && code !== -3) { this.status = description; this.publish() }
    })
    this.layout(this.bounds)
    this.publish()
    return tab
  }

  private close(tab: Tab) {
    this.tabs.delete(tab.id)
    this.tabOwner.delete(tab.id)
    const parent = tab.inRenderHost ? tab.renderHost!.contentView : this.preview
    parent.removeChildView(tab.view)
    tab.view.webContents.close()
    tab.renderHost?.destroy()
    if (this.activeId === tab.id) this.activeId = [...this.tabs.keys()].pop() || ''
    // 接管会话的最后一个标签关闭后，不能留下没有归还入口的暂停状态。
    const held = this.pausedSession
    if (held && ![...this.tabs.values()].some(t => held === '*' || t.sessionId === held)) {
      this.control('resume', held)
    }
    this.layout(this.bounds)
    this.publish()
  }

  private evaluate(tab: Tab, code: string): Promise<any> {
    // executeJavaScriptInIsolatedWorld 会把页面内抛的错统一压成
    // “Script failed to execute...”，真实原因（元素已失效/不可见）全丢。
    // 包一层把异常转成可读文本，调用方就能看到到底为什么失败。
    const wrapped = `(() => { try { return {v: (${code})} } catch (err) {
      return {e: (err && err.message) ? String(err.message) : String(err)}
    } })()`
    return tab.view.webContents.executeJavaScriptInIsolatedWorld(WORLD, [{ code: wrapped }], true)
      .then((result: any) => {
        if (result && typeof result === 'object' && 'e' in result) throw new Error(result.e)
        return result ? result.v : undefined
      })
  }

  private async cdp(tab: Tab, method: string, params: Record<string, unknown>) {
    const debuggerApi = tab.view.webContents.debugger
    if (!debuggerApi.isAttached()) {
      debuggerApi.attach('1.3')
      // 页面没在显示时（用户最小化了窗口）也要能出帧，否则截图会拿空图。
      await debuggerApi.sendCommand('Emulation.setFocusEmulationEnabled', { enabled: true }).catch(() => undefined)
    }
    return debuggerApi.sendCommand(method, params)
  }

  private async withFocus(tab: Tab, method: string, params: Record<string, unknown>) {
    await this.cdp(tab, 'Emulation.setFocusEmulationEnabled', { enabled: true })
    return this.cdp(tab, method, params)
  }

  private previewScale(tab: Tab) {
    if (tab.inRenderHost || tab.id !== this.activeId || !this.bounds) return 1
    return tab.previewLayout?.scale ?? previewScale(tab.viewport, this.bounds)
  }

  private metricsKey(tab: Tab) {
    return `${tab.viewport.width},${tab.viewport.height},${this.previewScale(tab)}`
  }

  private applyViewport(tab: Tab): Promise<void> {
    if (tab.viewportTask) return tab.viewportTask
    if (tab.inputLocked || tab.appliedMetrics === this.metricsKey(tab)) return Promise.resolve()
    // One worker per tab reads the newest target after every CDP response.
    // Intermediate drag positions never build an unbounded promise queue.
    let completed = false
    const task = Promise.resolve().then(async () => {
      while (!this.disposed && !tab.inputLocked && this.tabs.has(tab.id)) {
        const key = this.metricsKey(tab)
        if (tab.appliedMetrics === key) { completed = true; return }
        const viewport = { ...tab.viewport }
        const scale = this.previewScale(tab)
        tab.view.webContents.setZoomFactor(1)
        await this.cdp(tab, 'Emulation.setDeviceMetricsOverride', {
          ...viewport, deviceScaleFactor: 1, mobile: false, scale,
        })
        tab.appliedMetrics = key
      }
    }).finally(() => {
      if (tab.viewportTask !== task) return
      tab.viewportTask = undefined
      // A layout delivered between worker completion and this microtask must
      // still be applied, even if the pointer has already stopped moving.
      if (completed && !this.disposed && this.tabs.has(tab.id) && !tab.inputLocked && tab.appliedMetrics !== this.metricsKey(tab)) {
        void this.applyViewport(tab).catch(() => undefined)
      }
    })
    tab.viewportTask = task
    return task
  }

  private viewportFor(tab: Tab): ViewportSize {
    return tab.viewport
  }

  private viewportSize(tab: Tab): ViewportSize {
    return this.viewportFor(tab)
  }

  /**
   * 所有读取和操作使用同一个当前视口，后台标签保留自己的尺寸。
   */
  private async withViewport(tab: Tab): Promise<void> {
    await this.applyViewport(tab)
    // 新建的隐藏标签/刚换过视口时第一帧要等渲染器布局完，否则拿到空帧；
    // 同时避免在抽屉拖拽、面板展开的过渡动画中间抓图（那正是坐标最容易错的时候）。
    await this.waitLayout(tab)
  }

  /** 等页面尺寸稳定下来：布局完成且最近大半个窗口期没再变变。 */
  private async waitLayout(tab: Tab, timeoutMs = 600) {
    const deadline = Date.now() + timeoutMs
    let previous = ''
    while (Date.now() < deadline) {
      const size = String(await this.evaluate(tab, 'JSON.stringify([innerWidth,innerHeight])').catch(() => '[]'))
      const settled = size === previous && size !== '[]' && !size.includes('0,0')
      if (settled) return
      previous = size
      await new Promise(resolve => setTimeout(resolve, 60))
    }
  }

  /** Capture the current viewport without resizing or reloading the page. */
  private async grabImage(tab: Tab, timeoutMs = 8000): Promise<NativeImage> {
    const size={...tab.viewport}
    const origin = await this.evaluate(tab, '({x:scrollX,y:scrollY})')
    let timer: ReturnType<typeof setTimeout> | undefined
    try {
      const data = await Promise.race([
        this.cdp(tab, 'Page.captureScreenshot', {
          format: 'png', fromSurface: true, captureBeyondViewport: true,
          clip: { x: origin.x, y: origin.y, ...size, scale: 1 },
        }),
        new Promise<never>((_resolve, reject) => { timer = setTimeout(() => reject(new Error('截图超时，请稍后重试')), timeoutMs) }),
      ])
      const image = nativeImage.createFromBuffer(Buffer.from(String(data?.data || ''), 'base64'))
      if (image.isEmpty()) throw new Error('截图失败，请稍后重试')
      return image
    } finally {
      clearTimeout(timer)
    }
  }

  private screenshotResult(tab: Tab, image: NativeImage, state: string) {
    const size = this.viewportSize(tab)
    // CDP 已指定 CSS 像素和 DPR=1；禁止把窄面板截图拉伸成固定尺寸。
    const pixels = image.getSize()
    if (pixels.width !== size.width || pixels.height !== size.height) throw new Error('截图期间页面尺寸已变化，请重新截图')
    tab.screenshotId = randomUUID()
    tab.screenshotState = state
    return { tab_id: tab.id, screenshot_id: tab.screenshotId, width: size.width, height: size.height, image: image.toPNG().toString('base64') }
  }

  private heldByUser(sessionId: string) {
    return !!this.pausedSession && (this.pausedSession === '*' || this.pausedSession === sessionId)
  }

  // 正在操作某个标签的会话：同一标签仍互斥，不同标签/不同会话来去自由。
  private tabOwner = new Map<string, string>()

  private check(generation: number, manual: boolean, sessionId = '', revision = this.controlRevisions.get(sessionId) || 0) {
    if (this.disposed || generation !== this.generation || !manual &&
      (this.heldByUser(sessionId) || revision !== (this.controlRevisions.get(sessionId) || 0))) throw new Error('操作已取消或用户已接管')
  }

  private async observe(tab: Tab, options?: { mode?: string; selector?: string; max_chars?: number; max_elements?: number; delta?: boolean; observe_token?: string }) {
    const mode = options?.mode || 'interactive'
    if (!['interactive', 'full', 'text'].includes(mode)) throw new Error('read 的 mode 只支持 interactive、full、text')
    const selector = typeof options?.selector === 'string' ? options.selector.trim() : ''
    if (selector && selector.length > 300) throw new Error('read 的 selector 过长')
    const maxChars = Math.min(20000, Math.max(0, Number(options?.max_chars ?? 2000)))
    const maxElements = Math.min(300, Math.max(1, Number(options?.max_elements ?? (mode === 'interactive' ? 150 : 300))))
    const previous = tab.observation
    const tokenMatches = !options?.observe_token || tab.observeToken === options.observe_token
    const wantDelta = !!(options?.delta || options?.observe_token)
    const result = await this.evaluate(tab, observerScript({ mode, selector: selector || undefined, maxChars, maxElements }))
    if (result?.error) throw new Error(result.error)
    const elements: any[] = result.elements || []
    const current = { url: String(result.url || ''), text: String(result.text || ''), elements: new Map(elements.map((item: any) => [item.element_id, `${item.tag}|${item.role || ''}|${item.type || ''}|${item.label || ''}`])) }
    tab.snapshotId = randomUUID()
    const revision = (tab.observation?.revision || 0) + 1
    tab.observeToken = randomUUID()
    tab.observation = { revision, ...current }
    tab.elements = current.elements
    const delta = wantDelta && tokenMatches ? this.describeDelta(previous, current) : undefined
    return { ...result, tab_id: tab.id, snapshot_id: tab.snapshotId, observe_token: tab.observeToken, mode, ...(delta ? { delta } : {}) }
  }

  private describeDelta(previous: { url: string; text: string; elements: Map<string, string> } | undefined, current: { url: string; text: string; elements: Map<string, string> }) {
    if (!previous) return undefined
    const added = [...current.elements].filter(([id, fp]) => previous.elements.get(id) !== fp).map(([id, fp]) => `${id} ${fp}`)
    const removed = [...previous.elements].filter(([id, fp]) => current.elements.get(id) !== fp).map(([id]) => id)
    const urlChanged = previous.url !== current.url ? { from: previous.url, to: current.url } : undefined
    const textChanged = previous.text !== current.text ? { before: previous.text.slice(0, 600), after: current.text.slice(0, 600) } : undefined
    if (!added.length && !removed.length && !urlChanged && !textChanged) return { changed: false }
    return { changed: true, ...(urlChanged ? { url: urlChanged } : {}), ...(added.length ? { added_elements: added } : {}), ...(removed.length ? { removed_elements: removed } : {}), ...(textChanged ? { text: textChanged } : {}) }
  }

  async execute(tool: string, args: any, projectId: string, sessionId: string, manual = false, generation = this.generation, revision = this.controlRevisions.get(sessionId) || 0): Promise<any> {
    this.check(generation, manual, sessionId, revision)
    // 旧版这里用全局 owner 把整个浏览器锁给一个会话，导致“别的会话用过浏览器，
    // 这个会话就报正在被其他任务使用”。标签本身已按项目+会话隔离，锁到标签就够。
    if (!manual) this.activeSessions.add(sessionId)
    if (tool === 'tabs' && args.action === 'list') return { tabs: this.state().tabs.filter(t => t.projectId === projectId && t.sessionId === sessionId) }
    let tab = this.tabs.get(args.tab_id || '')
    if (tab && (tab.projectId !== projectId || !manual && tab.sessionId !== sessionId)) throw new Error('无权操作此标签')
    if (tab && !manual) {
      const holder = this.tabOwner.get(tab.id)
      if (holder && holder !== sessionId) throw new Error('这个标签正在被其他任务使用')
      this.tabOwner.set(tab.id, sessionId)
    }
    if (!tab && (tool === 'navigate' && args.action === 'open' || tool === 'tabs' && args.action === 'create')) tab = this.create(projectId, sessionId)
    if (!tab) throw new Error('标签不存在，请创建标签或查询 tabs')
    if (tool === 'tabs' && args.action === 'close') { this.close(tab); return { closed: args.tab_id } }
    // 前台只跟随用户选中的标签：Agent 在后台标签上干活不抢界面，
    // 否则多个会话并行时前台会来回跳。
    if (manual || tab.id === this.activeId) this.layout(this.bounds, tab.id)
    this.status = manual ? '' : `正在执行 browser.${tool}`
    this.publish()
    const wc = tab.view.webContents
    if (tool === 'navigate' || tool === 'tabs') {
      if (args.url) {
        const loading = wc.loadURL(this.url(args.url))
        await Promise.race([loading, new Promise<void>(resolve => setTimeout(resolve, 15000))])
      } else if (args.action === 'back' && wc.navigationHistory.canGoBack()) wc.navigationHistory.goBack()
      else if (args.action === 'forward' && wc.navigationHistory.canGoForward()) wc.navigationHistory.goForward()
      else if (args.action === 'reload') wc.reload()
      await this.withViewport(tab)
      this.check(generation, manual, sessionId, revision)
      return { tab_id: tab.id, url: wc.getURL() }
    }
    // 只有生成快照（read）和抓图（screenshot）需要等页面帧稳定：
    // 前者靠 getBoundingClientRect 判断元素可见性，后者要拿到完整渲染帧。
    // click/input/key/scroll/wait 按元素或实时坐标操作，applyViewport 应用最新尺寸即可，
    // 省掉 waitLayout 每调用 60~120ms 的等帧开销。
    if (tool === 'read' || tool === 'screenshot') {
      await this.withViewport(tab)
    } else {
      await this.applyViewport(tab)
    }
    this.check(generation, manual, sessionId, revision)
    if (tool === 'read') {
      return this.observe(tab, args)
    }
    if (tool === 'screenshot') {
      if (!tab.snapshotId) await this.observe(tab, { mode: 'interactive' })
      for (let attempt = 0; attempt < 3; attempt++) {
        if(attempt)await this.withViewport(tab)
        const viewportRevision=tab.viewportRevision
        const before = await this.pageState(tab)
        if(tab.viewportTask||tab.appliedMetrics!==this.metricsKey(tab))continue
        const image = await this.grabImage(tab)
        if (before === await this.pageState(tab)&&viewportRevision===tab.viewportRevision) return this.screenshotResult(tab, image, before)
      }
      throw new Error('截图期间页面持续调整尺寸、滚动或导航，请重新截图')
    }
    if (tool === 'input') {
      this.checkObserveToken(tab, args)
      const items = Array.isArray(args.items) ? args.items : []
      if (args.snapshot_id !== tab.snapshotId) {
        // 快照过期：先记住旧快照里各元素指向什么，刷新后逐个比对，仍指向同一元素才继续。
        const previous = new Map<string, string>()
        for (const item of items) previous.set(item.element_id, tab.elements?.get(item.element_id) || '')
        await this.observe(tab)
        for (const item of items) {
          if (!previous.get(item.element_id) || tab.elements?.get(item.element_id) !== previous.get(item.element_id)) {
            throw new Error('页面已变化，元素编号已过期；已刷新页面快照，请重新读取后再操作')
          }
        }
        args.snapshot_id = tab.snapshotId
      }
      for (const item of items) {
        this.check(generation, manual, sessionId, revision)
        // 每个字段重新按 element_id 定位并聚焦，字段之间页面可能已变化。
        const located = await this.evaluate(tab, `(() => {
          try {
            const s=window.__selp;
            if(!s) return {ok:false, error:'页面快照已失效，请重新 read 后再操作'};
            const idx=s.ids.indexOf(${JSON.stringify(item.element_id)});
            const e=idx>=0?s.list[idx]:null;
            if(!e?.isConnected) return {ok:false, error:'元素已从页面移除，请重新 read 后再操作'};
            if(e.hasAttribute('disabled') || e.getAttribute('aria-disabled') === 'true') return {ok:false, error:'元素当前已禁用'};
            e.scrollIntoView({block:'center',inline:'center'});
            e.focus();
            const r=e.getBoundingClientRect();
            if(!r.width||!r.height) return {ok:false, error:'元素当前不可见（可能被折叠或隐藏）'};
            if(document.activeElement !== e) return {ok:false, error:'元素无法获得焦点，可能被禁用或覆盖'};
            return {ok:true};
          } catch (err) { return {ok:false, error:'定位元素失败：'+((err && err.message) || err)} }
        })()`)
        if (!located?.ok) throw new Error(located?.error || '定位元素失败')
        if (item.replace !== false) {
          await this.evaluate(tab, `(() => { const e=document.activeElement; if(e?.select)e.select(); else {const r=document.createRange();r.selectNodeContents(e); const s=getSelection();s.removeAllRanges();s.addRange(r)} })()`)
        }
        this.check(generation, manual, sessionId, revision)
        await this.withFocus(tab, 'Input.insertText', { text: item.text })
      }
      return await this.finishWithObserve(tab, args, { tab_id: tab.id, action: tool, filled: items.length }, generation, manual, sessionId, revision)
    }
    if (tool === 'click' || tool === 'scroll' && args.element_id) {
      this.checkObserveToken(tab, args)
      // Keep reflow out of the short locate/click sequence. Resize requests
      // still invalidate the observation and apply immediately after release.
      if(tab.inputLocked)throw new Error('页面正在操作，请稍后重新读取')
      if(tab.viewportTask||tab.appliedMetrics!==this.metricsKey(tab))throw new Error('页面尺寸正在变化，请重新读取或截图')
      tab.inputLocked=true
      const viewportRevision=tab.viewportRevision
      const scale=this.previewScale(tab)
      try {
        let point: { x: number; y: number }
        if (args.element_id) {
          if (args.snapshot_id !== tab.snapshotId) {
            // 页面可能只是重绘、编号未变：先刷新快照，仍指向同一元素才继续；
            // 否则不猜，要求重新读取，避免点错元素。
            const previous = tab.elements?.get(args.element_id)
            await this.observe(tab)
            if (!previous || tab.elements?.get(args.element_id) !== previous) {
              throw new Error('页面已变化，元素编号已过期；已刷新页面快照，请重新读取后再操作')
            }
            args.snapshot_id = tab.snapshotId
          }
          const located = await this.evaluate(tab, `(() => {
            try {
              const s=window.__selp;
              if(!s) return {ok:false, error:'页面快照已失效，请重新 read 后再操作'};
              const idx=s.ids.indexOf(${JSON.stringify(args.element_id)});
              const e=idx>=0?s.list[idx]:null;
              if(!e?.isConnected) return {ok:false, error:'元素已从页面移除，请重新 read 后再操作'};
              if(e.hasAttribute('disabled') || e.getAttribute('aria-disabled') === 'true') return {ok:false, error:'元素当前已禁用'};
              e.scrollIntoView({block:'center',inline:'center'});
              const r=e.getBoundingClientRect();
              if(!r.width||!r.height) return {ok:false, error:'元素当前不可见（可能被折叠或隐藏）'};
              const x=r.x+r.width/2, y=r.y+r.height/2;
              if(x<0||y<0||x>=innerWidth||y>=innerHeight) return {ok:false, error:'元素中心不在可见区域内，请先滚动到目标位置'};
              const hit=document.elementFromPoint(x,y);
              if(hit && hit!==e && !e.contains(hit) && !hit.contains(e)) return {ok:false, error:'元素被其他内容遮挡：'+((hit.getAttribute('aria-label')||hit.innerText||hit.tagName||'').slice(0,60))};
              if(${JSON.stringify(tool)}==='scroll') e.scrollBy(${Number(args.x || 0)},${Number(args.y || 0)});
              return {ok:true, point:{x,y}};
            } catch (err) { return {ok:false, error:'定位元素失败：'+((err && err.message) || err)} }
          })()`)
          // 这里不再对比页面版本 revision：页面任何 DOM 变动（计时器、聚焦提示、广告轮播）
          // 都会让它加一，之前拿它做拦截时，Bing、维基这类页面 read 完再操作就全部报错。
          // 元素是否还能用看 isConnected，能不能点看尺寸，快照过期由外层的 snapshot_id 校验。
          if (!located?.ok) throw new Error(located?.error || '定位元素失败')
          point = located.point
        } else {
          if (!args.screenshot_id || args.screenshot_id !== tab.screenshotId || tab.screenshotState !== await this.pageState(tab)) throw new Error('坐标需要当前截图，请重新截图')
          const bounds = this.viewportSize(tab)
          if (!Number.isFinite(args.x) || !Number.isFinite(args.y) || args.x < 0 || args.y < 0 || args.x >= bounds.width || args.y >= bounds.height) throw new Error('坐标超出截图范围')
          point = { x: args.x, y: args.y }
        }
        this.check(generation, manual, sessionId, revision)
        if (tool === 'click') {
          wc.focus()
          const bounds = this.viewportSize(tab)
          if (point.x < 0 || point.y < 0 || point.x >= bounds.width || point.y >= bounds.height) throw new Error('目标不在可见区域')
          // CDP 输入使用预览表面坐标，截图和 DOM 使用页面 CSS 坐标。
          const inputPoint = { x: point.x * scale, y: point.y * scale }
          await this.cdp(tab, 'Input.dispatchMouseEvent', {type: 'mouseMoved', ...inputPoint})
          this.check(generation, manual, sessionId, revision)
          if(viewportRevision!==tab.viewportRevision)throw new Error('页面尺寸已变化，请重新读取或截图后操作')
          try {
            await this.withFocus(tab, 'Input.dispatchMouseEvent', { type:'mousePressed', ...inputPoint, button:'left',buttons:1,clickCount:1 })
          } finally {
            await this.withFocus(tab, 'Input.dispatchMouseEvent', { type:'mouseReleased', ...inputPoint, button:'left',buttons:0,clickCount:1 })
          }
        }
        return await this.finishWithObserve(tab, args, { tab_id: tab.id, action: tool }, generation, manual, sessionId, revision)
      } finally {
        tab.inputLocked=false
        this.layout(this.bounds)
      }
    }
    if (tool === 'key') {
      this.checkObserveToken(tab, args)
      wc.focus()
      const raw = String(args.key || '')
      const masks: Record<string,number> = { alt: 1, control: 2, meta: 4, shift: 8 }
      const modifiers = (args.modifiers || []).reduce((mask: number, name: string) => mask | masks[name], 0)
      // 传进来一串字符（比如 "bc"、中文）时按逐字符输入。
      // 之前只当单个键处理，charCodeAt 取首字符且不带 text，多字符整串被丢弃，一个字符都进不去。
      const literal = modifiers === 0 && [...raw].length > 1
      if (literal) {
        this.check(generation, manual, sessionId, revision)
        await this.withFocus(tab, 'Input.insertText', { text: raw })
        return await this.finishWithObserve(tab, args, { tab_id: tab.id, key: raw }, generation, manual, sessionId, revision)
      }
      const keys: Record<string, [string, number]> = { Enter: ['Enter',13], Tab: ['Tab',9], Escape: ['Escape',27], ArrowDown: ['ArrowDown',40], ArrowUp: ['ArrowUp',38], ArrowLeft: ['ArrowLeft',37], ArrowRight: ['ArrowRight',39], Backspace: ['Backspace',8], Delete: ['Delete',46], Space: [' ',32] }
      const [key, code] = keys[raw] || [raw, raw.toUpperCase().charCodeAt(0)]
      await this.withFocus(tab, 'Input.dispatchKeyEvent', { type: 'keyDown', key, windowsVirtualKeyCode: code, modifiers,
        ...(key === 'Enter' ? { text: '\r' } : key.length === 1 && !modifiers ? { text: key } : {}) })
      this.check(generation, manual, sessionId, revision)
      await this.cdp(tab, 'Input.dispatchKeyEvent', { type: 'keyUp', key, windowsVirtualKeyCode: code, modifiers })
      return await this.finishWithObserve(tab, args, { tab_id: tab.id, key: raw }, generation, manual, sessionId, revision)
    }
    if (tool === 'scroll') { await this.evaluate(tab, `window.scrollBy(${Number(args.x || 0)},${Number(args.y || 0)})`); return { tab_id: tab.id } }
    if (tool === 'wait') {
      const deadline = Date.now() + (args.timeout_seconds ?? 20) * 1000
      do {
        this.check(generation, manual, sessionId, revision)
        const match = await this.evaluate(tab, `(() => {const c=${JSON.stringify(args.condition)}; if(c.type==='url')return location.href.includes(c.value); if(c.type==='text')return !!document.body?.innerText.includes(c.value); const e=document.querySelector(c.value);const r=e?.getBoundingClientRect();return !!(r?.width&&r?.height)})()`)
        if (match) return { matched: true, tab_id: tab.id }
        await new Promise(resolve => setTimeout(resolve, 150))
      } while (Date.now() < deadline)
      throw new Error('等待条件超时，条件尚未满足')
    }
    throw new Error('未知浏览器操作')
  }

  private checkObserveToken(tab: Tab, args: any) {
    if (args?.observe_token && args.observe_token !== tab.observeToken) {
      throw new Error('页面已变化，观察回执基准已过期，请重新 read 后再操作')
    }
  }

  private async finishWithObserve(tab: Tab, args: any, base: any, generation: number, manual: boolean, sessionId: string, revision: number) {
    if (!args?.observe) return base
    const mode = args.observe === 'text' ? 'text' : args.observe === 'full' ? 'full' : 'interactive'
    const maxChars = mode === 'text' ? 3000 : 600
    const result = await this.observe(tab, { mode, max_chars: maxChars, delta: true, observe_token: args.observe_token })
    this.check(generation, manual, sessionId, revision)
    return { ...base, observe: result.delta || { changed: false }, snapshot_id: result.snapshot_id, observe_token: result.observe_token }
  }

  private async pageState(tab: Tab) {
    // Include a monotonic viewport revision: resize-away-and-back must also
    // invalidate old coordinates, even when dimensions end up identical.
    const view = this.viewportFor(tab)
    return this.evaluate(tab, `JSON.stringify([location.href,scrollX,scrollY,innerWidth,innerHeight])`)
      .then((state: string) => `${state}|${view.width}x${view.height}|${tab.viewportRevision}`)
  }

  control(action: 'takeover' | 'resume' | 'stop', sessionId = '') {
    const target = sessionId || this.pausedSession || this.tabs.get(this.activeId)?.sessionId || '*'
    if (target === '*') this.generation++
    else this.controlRevisions.set(target, (this.controlRevisions.get(target) || 0) + 1)
    if (action === 'takeover') {
      // 只暂停发起接管的会话；面板里没有标签时按“全部”处理。
      this.pausedSession = target
      this.status = '用户已接管'
    } else {
      // resume 和 stop 都必须清掉暂停：只清占用方会把暂停状态留给下一个任务，
      // 这就是之前“点了停止，之后所有会话的浏览器工具都卡住”的原因。
      if (target === '*' || this.pausedSession === target) this.pausedSession = ''
      this.status = this.pausedSession ? '用户已接管' : ''
      if (action === 'stop') {
        for (const owner of this.activeSessions) if (target === '*' || owner === target) this.activeSessions.delete(owner)
        for (const [id, owner] of this.tabOwner) if (target === '*' || owner === target) this.tabOwner.delete(id)
      }
    }
    for (const tab of this.tabs.values()) if (target === '*' || tab.sessionId === target) {
      tab.snapshotId=undefined;tab.observeToken=undefined;tab.observation=undefined;tab.screenshotId=undefined
    }
    this.notifyControl()
    this.publish()
    return this.state()
  }

  private notifyControl() {
    if (this.socket?.readyState !== WebSocket.OPEN) return
    this.socket.send(JSON.stringify({event:'control', paused: !!this.pausedSession, session_id: this.pausedSession}))
  }

  private connect() {
    if (this.disposed) return
    const socket = new WebSocket(this.backendUrl.replace(/^http/, 'ws') + '/api/browser/connect', { headers: { Authorization: `Bearer ${this.token}` }, maxPayload: 24 * 1024 * 1024 })
    this.socket = socket
    socket.on('error', () => undefined)
    socket.on('message', bytes => {
      let command: any
      try { command = JSON.parse(bytes.toString()) } catch { return }
      if (command.tool === 'release') {
        const wasPaused = this.pausedSession
        if (command.clear_pause && command.session_id && this.pausedSession === command.session_id) this.pausedSession = ''
        // 会话结束只收回它自己的标签和占用，其他会话的并行任务不受影响。
        this.activeSessions.delete(command.session_id)
        for (const [tabId, holder] of this.tabOwner) {
          if (holder === command.session_id) this.tabOwner.delete(tabId)
        }
        if (this.pausedSession !== wasPaused) { this.status = this.pausedSession ? '用户已接管' : ''; this.publish() }
        return
      }
      const generation = this.generation
      const revision = this.controlRevisions.get(command.session_id) || 0
      const budget = (Number(command.arguments?.timeout_seconds) || 20) * 1000 + 30000
      const key = String(command.session_id || '')
      // 同一会话串行、不同会话并行；队列条目跑完后清掉，避免 Map 无限增长。
      const previous = this.queues.get(key) ?? Promise.resolve()
      const next = previous.catch(() => undefined).then(async () => {
        let sent = false
        const reply = (response: any) => {
          if (sent) return
          sent = true
          if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(response))
        }
        // 页面卡在导航、executeJavaScript 或截图时，单个命令会一直不返回；
        // 没有超时兜底的话该会话的队列会永久堵死，后续请求全部排队到天荒地老。
        let timer: ReturnType<typeof setTimeout> | undefined
        const expired = new Promise<void>(resolve => { timer = setTimeout(resolve, budget) })
        const job = (async () => {
          try {
            this.check(generation, false, command.session_id, revision)
            const result = await this.execute(command.tool, command.arguments, command.project_id, command.session_id, false, generation, revision)
            reply({ request_id: command.request_id, result })
          } catch (error) {
            reply({ request_id: command.request_id, error: error instanceof Error ? error.message : String(error) })
          }
        })()
        await Promise.race([job, expired])
        clearTimeout(timer)
        reply({ request_id: command.request_id, error: '页面操作超时，结果未知；请重新读取页面确认状态', code: 'RESULT_UNKNOWN' })
        this.status = this.pausedSession ? '用户已接管' : ''
        this.publish()
      })
      this.queues.set(key, next)
      void next.finally(() => {
        if (this.queues.get(key) === next) this.queues.delete(key)
      })
    })
    socket.on('open', () => this.notifyControl())
    socket.on('close', () => {
      this.generation++
      this.activeSessions.clear()
      this.tabOwner.clear()
      this.queues.clear()
      if (!this.disposed) this.reconnect = setTimeout(() => this.connect(), 1500)
    })
  }

  dispose() {
    this.disposed = true
    this.generation++
    clearTimeout(this.reconnect)
    this.socket?.close()
    for (const tab of this.tabs.values()) {
      tab.view.webContents.close()
      tab.renderHost?.destroy()
    }
    this.tabs.clear()
    this.queues.clear()
    if (!this.window.isDestroyed()) this.window.contentView.removeChildView(this.preview)
  }
}

export function registerBrowserIPC(getService: () => BrowserService | null, getWindow: () => BrowserWindow | null) {
  ipcMain.on('browser:pan-gesture', (event, gesture: PreviewPanGesture) => getService()?.pan(event.sender, gesture))
  for (const channel of ['state', 'layout', 'command', 'control']) ipcMain.handle(`browser:${channel}`, async (event, ...args) => {
    if (event.sender !== getWindow()?.webContents) throw new Error('无权控制浏览器')
    const service = getService()
    if (!service) throw new Error('浏览器尚未就绪')
    if (channel === 'state') return service.state()
    if (channel === 'layout') return service.layout(args[0], args[1], args[2])
    if (channel === 'control') return service.control(args[0], String(args[1] || ''))
    return service.execute(args[0], args[1], args[2], args[3], true)
  })
}
