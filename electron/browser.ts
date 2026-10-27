import { BrowserWindow, WebContentsView, ipcMain, type Rectangle } from 'electron'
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
  // 元素编号 -> tag/role/type/label 指纹，用于过期后确认仍是同一个元素
  elements?: Map<string, string>
}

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
  private paused = false
  private owner = ''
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
      activeId: this.activeId, paused: this.paused, owner: this.owner, status: this.status }
  }

  private publish() {
    if (!this.disposed) this.window.webContents.send('browser:state', this.state())
  }

  layout(bounds: Rectangle | null, tabId?: string) {
    this.bounds = bounds && bounds.width > 0 && bounds.height > 0 ? {
      x: Math.max(0, Math.round(bounds.x)), y: Math.max(0, Math.round(bounds.y)),
      width: Math.max(1, Math.round(bounds.width)), height: Math.max(1, Math.round(bounds.height)),
    } : null
    if (tabId && this.tabs.has(tabId)) this.activeId = tabId
    for (const tab of this.tabs.values()) {
      const visible = !!this.bounds && tab.id === this.activeId
      if (visible) tab.view.setBounds(this.bounds!)
      tab.view.setVisible(visible)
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
    this.activeId = tab.id
    view.setVisible(false)
    const contents = view.webContents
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
    this.window.contentView.removeChildView(tab.view)
    tab.view.webContents.close()
    if (this.activeId === tab.id) this.activeId = [...this.tabs.keys()].pop() || ''
    this.layout(this.bounds)
    this.publish()
  }

  private evaluate(tab: Tab, code: string): Promise<any> {
    return tab.view.webContents.executeJavaScriptInIsolatedWorld(WORLD, [{ code }], true)
  }

  private async cdp(tab: Tab, method: string, params: Record<string, unknown>) {
    const debuggerApi = tab.view.webContents.debugger
    if (!debuggerApi.isAttached()) {
      debuggerApi.attach('1.3')
    }
    await debuggerApi.sendCommand('Emulation.setFocusEmulationEnabled', {enabled:true})
    return debuggerApi.sendCommand(method, params)
  }

  private check(generation: number, manual: boolean) {
    if (this.disposed || generation !== this.generation || !manual && this.paused) throw new Error('操作已取消或用户已接管')
  }

  private async observe(tab: Tab) {
    const result = await this.evaluate(tab, observerScript)
    tab.snapshotId = randomUUID()
    tab.elements = new Map((result.elements || []).map((item: any) => [item.element_id, `${item.tag}|${item.role || ''}|${item.type || ''}|${item.label || ''}`]))
    return { ...result, tab_id: tab.id, snapshot_id: tab.snapshotId }
  }

  async execute(tool: string, args: any, projectId: string, sessionId: string, manual = false, generation = this.generation): Promise<any> {
    this.check(generation, manual)
    if (!manual && this.owner && this.owner !== sessionId) throw new Error('浏览器正在被其他任务使用')
    if (!manual) this.owner = sessionId
    if (tool === 'tabs' && args.action === 'list') return { tabs: this.state().tabs.filter(t => t.projectId === projectId && t.sessionId === sessionId) }
    let tab = this.tabs.get(args.tab_id || '')
    if (tab && (tab.projectId !== projectId || !manual && tab.sessionId !== sessionId)) throw new Error('无权操作此标签')
    if (!tab && (tool === 'navigate' && args.action === 'open' || tool === 'tabs' && args.action === 'create')) tab = this.create(projectId, sessionId)
    if (!tab) throw new Error('标签不存在，请创建标签或查询 tabs')
    if (tool === 'tabs' && args.action === 'close') { this.close(tab); return { closed: args.tab_id } }
    this.activeId = tab.id
    this.layout(this.bounds)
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
      this.check(generation, manual)
      return { tab_id: tab.id, url: wc.getURL() }
    }
    if (tool === 'read') {
      return this.observe(tab)
    }
    if (tool === 'screenshot') {
      const bounds = tab.view.getBounds()
      if (!this.bounds) throw new Error('请先显示浏览器面板再截图')
      if (!tab.snapshotId) await this.observe(tab)
      const before = await this.pageState(tab)
      const image = (await wc.capturePage()).resize({ width: bounds.width, height: bounds.height })
      if (before !== await this.pageState(tab)) throw new Error('截图期间页面发生变化，请重新截图')
      tab.screenshotId = randomUUID()
      tab.screenshotState = before
      return { tab_id: tab.id, screenshot_id: tab.screenshotId, width: bounds.width, height: bounds.height, image: image.toPNG().toString('base64') }
    }
    if (tool === 'click' || tool === 'input' || tool === 'scroll' && args.element_id) {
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
        point = await this.evaluate(tab, `(() => {
          const s=window.__selp; if(!s || s.revision) throw Error('页面已变化，请重新读取');
          const e=s.elements[Number(${JSON.stringify(args.element_id)}.slice(1))];
          if(!e?.isConnected) throw Error('元素已失效');
          e.scrollIntoView({block:'center',inline:'center'});
          const r=e.getBoundingClientRect(); if(!r.width||!r.height) throw Error('元素不可见');
          if(${JSON.stringify(tool)}==='input') e.focus();
          if(${JSON.stringify(tool)}==='scroll') e.scrollBy(${Number(args.x || 0)},${Number(args.y || 0)});
          return {x:r.x+r.width/2,y:r.y+r.height/2};
        })()`)
      } else {
        if (!args.screenshot_id || args.screenshot_id !== tab.screenshotId || tab.screenshotState !== await this.pageState(tab)) throw new Error('坐标需要当前截图，请重新截图')
        const bounds = tab.view.getBounds()
        if (!Number.isFinite(args.x) || !Number.isFinite(args.y) || args.x < 0 || args.y < 0 || args.x >= bounds.width || args.y >= bounds.height) throw new Error('坐标超出截图范围')
        point = { x: args.x, y: args.y }
      }
      this.check(generation, manual)
      if (tool === 'click') {
        wc.focus()
        const bounds = tab.view.getBounds()
        if (point.x < 0 || point.y < 0 || point.x >= bounds.width || point.y >= bounds.height) throw new Error('目标不在可见区域')
        await this.cdp(tab, 'Input.dispatchMouseEvent', {type: 'mouseMoved', ...point})
        for (const type of ['mousePressed', 'mouseReleased']) {
          this.check(generation, manual)
          await this.cdp(tab, 'Input.dispatchMouseEvent', { type, ...point, button: 'left', buttons: type === 'mousePressed' ? 1 : 0, clickCount: 1 })
        }
      } else if (tool === 'input') {
        if (args.replace !== false) {
          await this.evaluate(tab, `(() => { const e=document.activeElement; if(e?.select)e.select(); else {const r=document.createRange();r.selectNodeContents(e); const s=getSelection();s.removeAllRanges();s.addRange(r)} })()`)
        }
        this.check(generation, manual)
        await this.cdp(tab, 'Input.insertText', { text: args.text })
      }
      return { tab_id: tab.id, action: tool }
    }
    if (tool === 'key') {
      wc.focus()
      const keys: Record<string, [string, number]> = { Enter: ['Enter',13], Tab: ['Tab',9], Escape: ['Escape',27], ArrowDown: ['ArrowDown',40], ArrowUp: ['ArrowUp',38], ArrowLeft: ['ArrowLeft',37], ArrowRight: ['ArrowRight',39], Backspace: ['Backspace',8], Delete: ['Delete',46], Space: [' ',32] }
      const [key, code] = keys[args.key] || [args.key, args.key.toUpperCase().charCodeAt(0)]
      const masks: Record<string,number> = { alt: 1, control: 2, meta: 4, shift: 8 }
      const modifiers = (args.modifiers || []).reduce((mask: number, name: string) => mask | masks[name], 0)
      await this.cdp(tab, 'Input.dispatchKeyEvent', { type: 'keyDown', key, windowsVirtualKeyCode: code, modifiers,
        ...(key === 'Enter' ? { text: '\r' } : key.length === 1 && !modifiers ? { text: key } : {}) })
      this.check(generation, manual)
      await this.cdp(tab, 'Input.dispatchKeyEvent', { type: 'keyUp', key, windowsVirtualKeyCode: code, modifiers })
      return { tab_id: tab.id, key: args.key }
    }
    if (tool === 'scroll') { await this.evaluate(tab, `window.scrollBy(${Number(args.x || 0)},${Number(args.y || 0)})`); return { tab_id: tab.id } }
    if (tool === 'wait') {
      const deadline = Date.now() + (args.timeout_seconds ?? 20) * 1000
      do {
        this.check(generation, manual)
        const match = await this.evaluate(tab, `(() => {const c=${JSON.stringify(args.condition)}; if(c.type==='url')return location.href.includes(c.value); if(c.type==='text')return !!document.body?.innerText.includes(c.value); const e=document.querySelector(c.value);const r=e?.getBoundingClientRect();return !!(r?.width&&r?.height)})()`)
        if (match) return { matched: true, tab_id: tab.id }
        await new Promise(resolve => setTimeout(resolve, 150))
      } while (Date.now() < deadline)
      throw new Error('等待条件超时，条件尚未满足')
    }
    throw new Error('未知浏览器操作')
  }

  private async pageState(tab: Tab) {
    const page = await this.evaluate(tab, `JSON.stringify([location.href,scrollX,scrollY,innerWidth,innerHeight,window.__selp?.revision])`)
    return JSON.stringify([tab.view.getBounds(), page])
  }

  control(action: 'takeover' | 'resume' | 'stop') {
    this.generation++
    this.paused = action !== 'resume'
    if (action === 'stop') this.owner = ''
    this.status = this.paused ? '用户已接管' : ''
    for (const tab of this.tabs.values()) {tab.snapshotId=undefined;tab.screenshotId=undefined}
    if (this.socket?.readyState === WebSocket.OPEN) this.socket.send(JSON.stringify({event:'control',paused:this.paused}))
    this.publish()
    return this.state()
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
        if (this.owner === command.session_id) { this.generation++; this.owner = ''; this.status = ''; this.publish() }
        return
      }
      const generation = this.generation
      this.queue = this.queue.catch(() => undefined).then(async () => {
        let response: any
        try {
          this.check(generation, false)
          const result = await this.execute(command.tool, command.arguments, command.project_id, command.session_id, false, generation)
          response = { request_id: command.request_id, result }
        } catch (error) {
          response = { request_id: command.request_id, error: error instanceof Error ? error.message : String(error) }
        }
        if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(response))
        this.status = this.paused ? '用户已接管' : ''
        this.publish()
      })
    })
    socket.on('close', () => {
      this.generation++
      this.owner = ''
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
    if (channel === 'control') return service.control(args[0])
    if (service.state().owner && !service.state().paused) service.control('takeover')
    return service.execute(args[0], args[1], args[2], args[3], true)
  })
}
