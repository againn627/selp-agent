import { BrowserWindow, WebContentsView, ipcMain, nativeImage, type NativeImage, type Rectangle } from 'electron'
import WebSocket from 'ws'
import { randomUUID, createHash } from 'crypto'

interface Tab {
  id: string
  projectId: string
  sessionId: string
  view: WebContentsView
  snapshotId?: string
  screenshotId?: string
  screenshotState?: string
  // 隐藏标签用 CDP 模拟出来的视口尺寸；可见标签用真实 bounds，不读这个字段。
  viewport?: { width: number; height: number }
  // 元素编号 -> tag/role/type/label 指纹，用于过期后确认仍是同一个元素
  elements?: Map<string, string>
}

// 面板没显示、页面还没布局时的默认视口：有尺寸才能取元素坐标和截图。
const DEFAULT_VIEWPORT: Rectangle = { x: 0, y: 0, width: 1280, height: 800 }

const WORLD = 999
const observerScript = `(() => {
  const visible = e => { const r=e.getBoundingClientRect(); const s=getComputedStyle(e); return r.width>0 && r.height>0 && s.visibility!=='hidden' && s.display!=='none' };
  const elements = [...document.querySelectorAll('a,button,input,textarea,select,[role="button"],[role="link"],[contenteditable="true"]')].filter(visible).slice(0,300);
  window.__selp?.observer?.disconnect();
  const state = {elements, revision:0};
  state.observer = new MutationObserver(() => state.revision++);
  state.observer.observe(document.documentElement,{childList:true,subtree:true,characterData:true,attributes:true});
  window.__selp = state;
  return {url:location.href,title:document.title,text:document.body?.innerText.slice(0,20000)||'',
    frames:[...document.querySelectorAll('iframe')].map(f=>({src:f.src,title:f.title})),
    elements:elements.map((e,i)=>({element_id:'e'+i,tag:e.tagName.toLowerCase(),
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
  private queue: Promise<unknown> = Promise.resolve()
  private generation = 0
  // 暂停只对发起接管的那个会话生效：* 表示没有归属会话（面板里没有标签时点的接管）。
  // 之前用全局布尔，一个会话点了停止或接管，别的会话的浏览器工具就再也起不来。
  private pausedSession = ''
  // 正在使用浏览器的会话；一个会话一个标签集合，互不影响。
  private activeSessions = new Set<string>()
  private lastBounds: Rectangle | null = null
  private disposed = false
  private status = ''

  constructor(private window: BrowserWindow, private backendUrl: string, private token: string) {
    this.connect()
    window.on('closed', () => this.dispose())
    window.webContents.on('did-start-navigation', (_event, _url, _inPlace, mainFrame) => {
      if (mainFrame) this.layout(null)
    })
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

  layout(bounds: Rectangle | null, tabId?: string) {
    const next = bounds && bounds.width > 0 && bounds.height > 0 ? {
      x: Math.max(0, Math.round(bounds.x)), y: Math.max(0, Math.round(bounds.y)),
      width: Math.max(1, Math.round(bounds.width)), height: Math.max(1, Math.round(bounds.height)),
    } : null
    this.bounds = next
    if (next) this.lastBounds = next
    if (tabId && this.tabs.has(tabId)) this.activeId = tabId
    // 隐藏的标签也要给一个真实视口：否则页面布局宽度是 0，元素坐标全是 0，
    // capturePage 也会拿不到显示面。后台标签能正常读、点、截图靠的就是这一步。
    const fallback = this.lastBounds ?? DEFAULT_VIEWPORT
    for (const tab of this.tabs.values()) {
      const visible = !!this.bounds && tab.id === this.activeId
      tab.view.setBounds(visible ? this.bounds! : fallback)
      tab.view.setVisible(visible)
      // 用户在看这个标签时用真实视口，把模拟视口撤掉。
      if (visible) this.clearViewport(tab)
    }
  }

  private url(raw: string) {
    const url = new URL(raw)
    if (!['http:', 'https:', 'about:'].includes(url.protocol) || url.protocol === 'about:' && raw !== 'about:blank') throw new Error('只支持 HTTP 或 HTTPS 网页')
    return url.href
  }

  private create(projectId: string, sessionId: string) {
    const partition = `persist:browser-${createHash('sha256').update(projectId).digest('hex').slice(0,24)}`
    const view = new WebContentsView({ webPreferences: { partition, sandbox: true, contextIsolation: true, nodeIntegration: false, webSecurity: true } })
    const tab: Tab = { id: randomUUID(), projectId, sessionId, view }
    this.tabs.set(tab.id, tab)
    this.window.contentView.addChildView(view)
    // 面板没在显示时新标签直接接前台；面板正在看别的标签时不抢，
    // 否则并行会话会互相把对方挤下去。
    if (!this.bounds) this.activeId = tab.id
    view.setVisible(false)
    const contents = view.webContents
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
    contents.on('did-start-navigation', () => { tab.snapshotId = undefined; tab.screenshotId = undefined })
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
    this.window.contentView.removeChildView(tab.view)
    tab.view.webContents.close()
    if (this.activeId === tab.id) this.activeId = [...this.tabs.keys()].pop() || ''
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

  /**
   * 给隐藏标签模拟一个真实视口。
   * 隐藏的 WebContentsView 视口会变成 0×0，元素坐标全算成 0，也拿不到帧；
   * 用 CDP 视口模拟就能在不显示标签的前提下把布局和坐标弄对，界面完全不动。
   */
  private async applyViewport(tab: Tab, size: { width: number; height: number }) {
    const width = Math.max(320, Math.round(size.width))
    const height = Math.max(240, Math.round(size.height))
    tab.viewport = { width, height }
    await this.cdp(tab, 'Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: false }).catch(() => undefined)
  }
  private clearViewport(tab: Tab) {
    if (!tab.viewport) return
    tab.viewport = undefined
    void this.cdp(tab, 'Emulation.clearDeviceMetricsOverride', {}).catch(() => undefined)
  }

  /**
   * 页面导航后模拟视口会失效，清空再设一次才能恢复；实测这一步不需要把标签显示出来。
   */
  private async resetViewport(tab: Tab, size: { width: number; height: number }) {
    await this.cdp(tab, 'Emulation.clearDeviceMetricsOverride', {}).catch(() => undefined)
    await new Promise(resolve => setTimeout(resolve, 60))
    await this.applyViewport(tab, size)
  }

  /** 当前标签的“虚拟”视口尺寸：隐藏标签是模拟视口，可见标签是真实 bounds。 */
  private viewportSize(tab: Tab) {
    if (tab.id === this.activeId && this.bounds) return this.bounds
    return tab.viewport ?? this.lastBounds ?? DEFAULT_VIEWPORT
  }

  /**
   * 隐藏标签的操作前准备：只补一个模拟视口，不把标签显示出来。
   * 原来这里 setVisible(true) 抢界面，两个会话同时干活时会互相把面板盖掉。
   */
  private async withViewport(tab: Tab): Promise<() => void> {
    if (tab.id === this.activeId && this.bounds) return () => undefined
    const same = tab.viewport && tab.viewport.width === this.viewportSize(tab).width && tab.viewport.height === this.viewportSize(tab).height
    if (!same) await this.applyViewport(tab, this.viewportSize(tab))
    // 新建的隐藏标签/刚换过视口时第一帧要等渲染器布局完，否则拿到空帧；
    // 同时避免在抽屉拖拽、面板展开的过渡动画中间抓图（那正是坐标最容易错的时候）。
    await this.waitLayout(tab)
    return () => undefined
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

  /**
   * 抓一张图。
   * 隐藏标签的 capturePage 本来拿不到帧，配合模拟视口就能稳定出图（实测约 100ms）；
   * 失败时清空重设视口再试，最后才退回 CDP 截图。
   */
  private async grabImage(tab: Tab, timeoutMs = 8000): Promise<NativeImage> {
    const started = Date.now()
    const size = this.viewportSize(tab)
    for (let attempt = 0; attempt < 4 && Date.now() - started < timeoutMs; attempt++) {
      if (attempt === 1) await this.resetViewport(tab, size)
      if (attempt > 1) {
        tab.view.webContents.invalidate()
        await new Promise(resolve => setTimeout(resolve, 80))
      }
      const image = await Promise.race([
        tab.view.webContents.capturePage().catch(() => null),
        new Promise<null>(resolve => setTimeout(() => resolve(null), 1500)),
      ])
      if (image && !image.isEmpty() && image.toPNG().length) return image
    }
    // 某些页面（WebGL、视频）在隐藏态拿不到合成帧，这时只能短暂显示一下。
    const restore = await this.revealBriefly(tab)
    try {
      return nativeImage.createFromBuffer(await this.grabImageByCdp(tab, 5000))
    } finally {
      restore()
    }
  }

  /** 兜底：把标签临时显示出来再抓图，抓完立刻收回。 */
  private async revealBriefly(tab: Tab): Promise<() => void> {
    const visible = tab.view.getVisible?.() ?? false
    const bounds = tab.view.getBounds()
    const size = this.viewportSize(tab)
    this.clearViewport(tab)
    tab.view.setBounds({ x: 0, y: 0, width: size.width, height: size.height })
    tab.view.setVisible(true)
    await new Promise(resolve => setTimeout(resolve, 200))
    return () => {
      tab.view.setBounds(bounds)
      if (!visible) tab.view.setVisible(false)
      void this.applyViewport(tab, size)
    }
  }

  private async grabImageByCdp(tab: Tab, timeoutMs = 8000): Promise<Buffer> {
    const image = await Promise.race([
      this.cdp(tab, 'Page.captureScreenshot', { format: 'png', fromSurface: false, captureBeyondViewport: false })
        .then(data => Buffer.from(String(data?.data || ''), 'base64')),
      new Promise<null>(resolve => setTimeout(() => resolve(null), timeoutMs)),
    ])
    if (!image || !image.length) throw new Error('截图失败，请稍后重试')
    return image
  }

  private screenshotResult(tab: Tab, image: NativeImage, state: string) {
    const size = this.viewportSize(tab)
    // 抓到的帧是显示器的物理像素（比如系统缩放 175% 时 1280 宽的页面会出 2240 的图），
    // 而点击坐标用的是 CSS 像素。不缩放回去的话，看图点出来的坐标会差一个缩放倍数。
    const pixels = image.getSize()
    const output = pixels.width === size.width && pixels.height === size.height
      ? image
      : image.resize({ width: size.width, height: size.height, quality: 'best' })
    tab.screenshotId = randomUUID()
    tab.screenshotState = state
    return { tab_id: tab.id, screenshot_id: tab.screenshotId, width: size.width, height: size.height, image: output.toPNG().toString('base64') }
  }

  private heldByUser(sessionId: string) {
    return !!this.pausedSession && (this.pausedSession === '*' || this.pausedSession === sessionId)
  }

  // 正在操作某个标签的会话：同一标签仍互斥，不同标签/不同会话来去自由。
  private tabOwner = new Map<string, string>()

  private check(generation: number, manual: boolean, sessionId = '') {
    if (this.disposed || generation !== this.generation || !manual && this.heldByUser(sessionId)) throw new Error('操作已取消或用户已接管')
  }

  private async observe(tab: Tab) {
    const result = await this.evaluate(tab, observerScript)
    tab.snapshotId = randomUUID()
    tab.elements = new Map((result.elements || []).map((item: any) => [item.element_id, `${item.tag}|${item.role || ''}|${item.type || ''}|${item.label || ''}`]))
    return { ...result, tab_id: tab.id, snapshot_id: tab.snapshotId }
  }

  async execute(tool: string, args: any, projectId: string, sessionId: string, manual = false, generation = this.generation): Promise<any> {
    this.check(generation, manual, sessionId)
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
      this.check(generation, manual, sessionId)
      return { tab_id: tab.id, url: wc.getURL() }
    }
    if (tool === 'read') {
      return this.observe(tab)
    }
    if (tool === 'screenshot') {
      // 隐藏标签补一个模拟视口即可，不改 bounds、不显示视图，界面不会闪。
      const restore = await this.withViewport(tab)
      try {
        if (!tab.snapshotId) await this.observe(tab)
        const before = await this.pageState(tab)
        let image = await this.grabImage(tab)
        // 截图期间用户在拖拽改尺寸、展开面板：等尺寸稳定后重截，而不是报错。
        // 拖得太快时一直不稳定：最多等 1.5 秒，仍不稳定就按当前帧给图（尺寸取当前视口），
        // 不做无意义的报错把整个流程卡死。
        const settleDeadline = Date.now() + 1500
        while (before !== await this.pageState(tab) && Date.now() < settleDeadline) {
          await this.waitLayout(tab)
          await this.withViewport(tab)
          image = await this.grabImage(tab)
        }
        return this.screenshotResult(tab, image, await this.pageState(tab))
      } finally {
        restore()
      }
    }
    if (tool === 'click' || tool === 'input' || tool === 'scroll' && args.element_id) {
      // 坐标靠视口计算，后台标签先临时给个真实尺寸，完事再恢复。
      const restore = await this.withViewport(tab)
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
              const e=s.elements[Number(${JSON.stringify(args.element_id)}.slice(1))];
              if(!e?.isConnected) return {ok:false, error:'元素已从页面移除，请重新 read 后再操作'};
              e.scrollIntoView({block:'center',inline:'center'});
              const r=e.getBoundingClientRect();
              if(!r.width||!r.height) return {ok:false, error:'元素当前不可见（可能被折叠或隐藏）'};
              if(${JSON.stringify(tool)}==='input') e.focus();
              if(${JSON.stringify(tool)}==='scroll') e.scrollBy(${Number(args.x || 0)},${Number(args.y || 0)});
              return {ok:true, point:{x:r.x+r.width/2,y:r.y+r.height/2}};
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
        this.check(generation, manual, sessionId)
        if (tool === 'click') {
          wc.focus()
          const bounds = this.viewportSize(tab)
          if (point.x < 0 || point.y < 0 || point.x >= bounds.width || point.y >= bounds.height) throw new Error('目标不在可见区域')
          await this.cdp(tab, 'Input.dispatchMouseEvent', {type: 'mouseMoved', ...point})
          for (const type of ['mousePressed', 'mouseReleased']) {
            this.check(generation, manual, sessionId)
            await this.withFocus(tab, 'Input.dispatchMouseEvent', { type, ...point, button: 'left', buttons: type === 'mousePressed' ? 1 : 0, clickCount: 1 })
          }
        } else if (tool === 'input') {
          if (args.replace !== false) {
            await this.evaluate(tab, `(() => { const e=document.activeElement; if(e?.select)e.select(); else {const r=document.createRange();r.selectNodeContents(e); const s=getSelection();s.removeAllRanges();s.addRange(r)} })()`)
          }
          this.check(generation, manual, sessionId)
          await this.withFocus(tab, 'Input.insertText', { text: args.text })
        }
        return { tab_id: tab.id, action: tool }
      } finally {
        restore()
      }
    }
    if (tool === 'key') {
      wc.focus()
      const raw = String(args.key || '')
      const masks: Record<string,number> = { alt: 1, control: 2, meta: 4, shift: 8 }
      const modifiers = (args.modifiers || []).reduce((mask: number, name: string) => mask | masks[name], 0)
      // 传进来一串字符（比如 "bc"、中文）时按逐字符输入。
      // 之前只当单个键处理，charCodeAt 取首字符且不带 text，多字符整串被丢弃，一个字符都进不去。
      const literal = modifiers === 0 && [...raw].length > 1
      if (literal) {
        this.check(generation, manual, sessionId)
        await this.withFocus(tab, 'Input.insertText', { text: raw })
        return { tab_id: tab.id, key: raw }
      }
      const keys: Record<string, [string, number]> = { Enter: ['Enter',13], Tab: ['Tab',9], Escape: ['Escape',27], ArrowDown: ['ArrowDown',40], ArrowUp: ['ArrowUp',38], ArrowLeft: ['ArrowLeft',37], ArrowRight: ['ArrowRight',39], Backspace: ['Backspace',8], Delete: ['Delete',46], Space: [' ',32] }
      const [key, code] = keys[raw] || [raw, raw.toUpperCase().charCodeAt(0)]
      await this.withFocus(tab, 'Input.dispatchKeyEvent', { type: 'keyDown', key, windowsVirtualKeyCode: code, modifiers,
        ...(key === 'Enter' ? { text: '\r' } : key.length === 1 && !modifiers ? { text: key } : {}) })
      this.check(generation, manual, sessionId)
      await this.cdp(tab, 'Input.dispatchKeyEvent', { type: 'keyUp', key, windowsVirtualKeyCode: code, modifiers })
      return { tab_id: tab.id, key: raw }
    }
    if (tool === 'scroll') { await this.evaluate(tab, `window.scrollBy(${Number(args.x || 0)},${Number(args.y || 0)})`); return { tab_id: tab.id } }
    if (tool === 'wait') {
      const deadline = Date.now() + (args.timeout_seconds ?? 20) * 1000
      do {
        this.check(generation, manual, sessionId)
        const match = await this.evaluate(tab, `(() => {const c=${JSON.stringify(args.condition)}; if(c.type==='url')return location.href.includes(c.value); if(c.type==='text')return !!document.body?.innerText.includes(c.value); const e=document.querySelector(c.value);const r=e?.getBoundingClientRect();return !!(r?.width&&r?.height)})()`)
        if (match) return { matched: true, tab_id: tab.id }
        await new Promise(resolve => setTimeout(resolve, 150))
      } while (Date.now() < deadline)
      throw new Error('等待条件超时，条件尚未满足')
    }
    throw new Error('未知浏览器操作')
  }

  private async pageState(tab: Tab) {
    // 只比“截图坐标还有没有意义”的状态：地址、滚动位置、视口尺寸。
    // 不能把元素版本 revision 算进来：面板展开、折叠、改窗口大小都会让页面响应式重排，
    // revision 跟着变，之前算进来时这些时候截图会直接报“页面发生变化”。
    const view = tab.id === this.activeId && this.bounds
      ? this.bounds
      : tab.viewport ?? this.lastBounds ?? DEFAULT_VIEWPORT
    return this.evaluate(tab, `JSON.stringify([location.href,scrollX,scrollY,innerWidth,innerHeight])`)
      .then((state: string) => `${state}|${view.width}x${view.height}`)
  }

  control(action: 'takeover' | 'resume' | 'stop', sessionId = '') {
    this.generation++
    if (action === 'takeover') {
      // 只暂停发起接管的会话；面板里没有标签时按“全部”处理。
      this.pausedSession = sessionId || this.tabs.get(this.activeId)?.sessionId || '*'
      this.status = '用户已接管'
    } else {
      // resume 和 stop 都必须清掉暂停：只清占用方会把暂停状态留给下一个任务，
      // 这就是之前“点了停止，之后所有会话的浏览器工具都卡住”的原因。
      this.pausedSession = ''
      this.status = ''
      if (action === 'stop') {
        this.activeSessions.clear()
        this.tabOwner.clear()
      }
    }
    for (const tab of this.tabs.values()) {tab.snapshotId=undefined;tab.screenshotId=undefined}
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
      const budget = (Number(command.arguments?.timeout_seconds) || 20) * 1000 + 30000
      this.queue = this.queue.catch(() => undefined).then(async () => {
        let sent = false
        const reply = (response: any) => {
          if (sent) return
          sent = true
          if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(response))
        }
        // 页面卡在导航、executeJavaScript 或截图时，单个命令会一直不返回；
        // 没有超时兜底的话整条串行队列会永久堵死，后续请求全部排队到天荒地老。
        let timer: ReturnType<typeof setTimeout> | undefined
        const expired = new Promise<void>(resolve => { timer = setTimeout(resolve, budget) })
        const job = (async () => {
          try {
            this.check(generation, false, command.session_id)
            const result = await this.execute(command.tool, command.arguments, command.project_id, command.session_id, false, generation)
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
    })
    socket.on('open', () => this.notifyControl())
    socket.on('close', () => {
      this.generation++
      this.activeSessions.clear()
      this.tabOwner.clear()
      if (!this.disposed) this.reconnect = setTimeout(() => this.connect(), 1500)
    })
  }

  dispose() {
    this.disposed = true
    this.generation++
    clearTimeout(this.reconnect)
    this.socket?.close()
    for (const tab of this.tabs.values()) tab.view.webContents.close()
    this.tabs.clear()
  }
}

export function registerBrowserIPC(getService: () => BrowserService | null, getWindow: () => BrowserWindow | null) {
  for (const channel of ['state', 'layout', 'command', 'control']) ipcMain.handle(`browser:${channel}`, async (event, ...args) => {
    if (event.sender !== getWindow()?.webContents) throw new Error('无权控制浏览器')
    const service = getService()
    if (!service) throw new Error('浏览器尚未就绪')
    if (channel === 'state') return service.state()
    if (channel === 'layout') return service.layout(args[0], args[1])
    if (channel === 'control') return service.control(args[0], String(args[1] || ''))
    return service.execute(args[0], args[1], args[2], args[3], true)
  })
}
