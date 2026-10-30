import { useEffect } from 'react'
import { useAppStore } from '@/stores/appStore'
import { useBackgroundStore } from '@/stores/backgroundStore'

const BACKGROUND_VARS = ['--bg-image', '--bg-scrim', '--bg-blur']

/**
 * 把背景图配置落到 <html> 的 CSS 变量上。
 *
 * 只在这一个地方碰 DOM，其余组件全靠 variables.css / global.css 里的变量自动跟随，
 * 所以选图、调遮罩都不会触发 React 重渲染。
 * 各层面的不透度是 global.css 里的固定值，不跟着遮罩算：遮罩是唯一的旋钮，
 * 两个量一起动会互相抵消，调了看不出区别。
 */
export default function BackgroundLayer() {
  const configured = useAppStore((state) => state.config?.ui?.background)
  const background = useBackgroundStore((state) => state.background)
  const url = useBackgroundStore((state) => state.url)

  useEffect(() => {
    useBackgroundStore.getState().apply(configured)
  }, [configured])

  // 图片被外部删掉或协议读不到时，面板会半透明却没有图垫在下面，界面发灰；
  // 所以先确认这张图真能加载，再打开半透明。
  useEffect(() => {
    const root = document.documentElement
    const reset = () => {
      root.removeAttribute('data-background')
      for (const name of BACKGROUND_VARS) root.style.removeProperty(name)
    }
    if (!url) {
      reset()
      return
    }

    let disposed = false
    const image = new Image()
    image.onload = () => {
      if (disposed) return
      root.style.setProperty('--bg-image', `url("${url}")`)
      root.style.setProperty('--bg-scrim', String(background.scrim / 100))
      root.style.setProperty('--bg-blur', `${background.blur}px`)
      root.setAttribute('data-background', 'on')
    }
    image.onerror = () => { if (!disposed) reset() }
    image.src = url

    return () => { disposed = true }
  }, [url, background])

  return null
}
