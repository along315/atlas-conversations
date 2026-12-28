import { useEffect, useRef, useState, type ReactNode } from "react"
import { AlertCircle, ChevronLeft, ChevronRight, LoaderCircle, RefreshCw, X } from "lucide-react"
import { api } from "./api"

type Load<T> = { key: string; data?: T; error?: string }

/** 将异常安全转换为界面文本。参数 cause 为未知异常，返回中文提示字符串，不抛异常。 */
export function failure(cause: unknown) {
  return cause instanceof Error ? cause.message : "操作未完成，请稍后重试。"
}

/** 加载当前店铺的数据。参数 path 为接口路径或空值，epoch 为刷新序号，返回泛型结果、错误和重试方法。请求异常归入状态。 */
export function useQuery<T>(path: string | null, epoch = 0) {
  const [attempt, setAttempt] = useState(0)
  const [result, setResult] = useState<Load<T>>({key: ""})
  const key = JSON.stringify([path, epoch, attempt])
  /** 发起一次可取消的读取。无参数，返回清理函数或空值，无外抛异常。 */
  useEffect(() => {
    if (!path) return
    const controller = new AbortController()
    /** 写入本次响应。参数 url 为同源路径字符串，返回空任务，失败转为错误状态。 */
    async function read(url: string) {
      try {
        const data = await api<T>(url, {signal: controller.signal})
        if (!controller.signal.aborted) setResult({key, data})
      } catch (cause) {
        if (!controller.signal.aborted) setResult({key, error: failure(cause)})
      }
    }
    void read(path)
    /** 离开查询后取消请求。无参数、返回值及异常。 */
    return () => controller.abort()
  }, [path, key])
  /** 重新读取相同筛选条件。无参数、返回值及异常。 */
  function retry() { setAttempt(attempt + 1) }
  // 防止切换资源的一帧内仍可对上一个对象执行审核操作。
  return {data: result.key === key ? result.data : undefined, error: result.key === key ? result.error : undefined, retry}
}

/** 渲染异步区域。参数 state 携带错误字符串及重试方法，返回加载或错误节点，不抛异常。 */
export function Waiting(state: {error?: string; retry: () => void}) {
  return state.error
    ? <div role="alert" className="notice danger"><AlertCircle size={17}/>{state.error}<button className="small" onClick={state.retry}><RefreshCw/>重试</button></div>
    : <div role="status" className="loading"><LoaderCircle size={18}/> 正在读取…</div>
}

/** 呈现分页控制。参数为数字偏移、每页数量、总量和接收新偏移的函数，返回分页或空节点，不抛异常。 */
export function Pages({offset, limit, total, move}: {offset: number; limit: number; total: number; move: (value: number) => void}) {
  if (total <= limit && !offset) return null
  /** 跳到上一页。无参数、返回值及异常。 */
  function previous() { move(Math.max(0, offset-limit)) }
  /** 跳到下一页。无参数、返回值及异常。 */
  function next() { move(offset + limit) }
  return <div className="pagination">
    <button aria-label="上一页" className="icon-btn" disabled={!offset} onClick={previous}><ChevronLeft/></button>
    <span>{Math.floor(offset/limit)+1} / {Math.max(1, Math.ceil(total/limit))} · 共 {total} 条</span>
    <button aria-label="下一页" className="icon-btn" disabled={offset+limit>=total} onClick={next}><ChevronRight/></button>
  </div>
}

/** 提供原生焦点圈定的弹窗。参数为标题字符串、内容节点、可选锁定标志及关闭函数，返回对话框。无外抛异常。 */
export function Dialog({title, children, close, locked = false}: {title: string; children: ReactNode; close: () => void; locked?: boolean}) {
  const ref = useRef<HTMLDialogElement>(null)
  /** 打开并随卸载关闭弹窗。无参数，返回回收焦点的清理函数，不抛异常。 */
  useEffect(() => {
    const node = ref.current!
    node.showModal()
    /** 关闭弹窗。无参数、返回值及异常。 */
    return () => node.close()
  }, [])
  /** 响应系统取消。参数 event 是原生取消事件的 React 包装，无返回值及异常。 */
  function cancel(event: React.SyntheticEvent) {
    event.preventDefault()
    if (!locked) close()
  }
  return <dialog ref={ref} aria-label={title} className="modal" onCancel={cancel}>
    <div className="modal-head"><h2>{title}</h2><button className="icon-btn" type="button" aria-label="关闭" disabled={locked} onClick={close}><X/></button></div>
    <div className="modal-body">{children}</div>
  </dialog>
}

/** 处理移动端抽屉。无参数，返回菜单按钮引用、展开标志、开关函数。无外抛异常。 */
export function useMenu() {
  const button = useRef<HTMLButtonElement>(null)
  const [open, setOpen] = useState(false)
  /** 切换抽屉。无参数、返回值及异常。 */
  function toggle() { setOpen(!open) }
  /** 关闭抽屉。无参数、返回值及异常。 */
  function close() { setOpen(false) }
  /** 维持键盘可达性。无参数，返回事件清理函数或空值，不抛异常。 */
  useEffect(() => {
    if (!open) return
    const trigger = button.current
    const wide = matchMedia("(min-width: 901px)")
    document.querySelector<HTMLButtonElement>("#nav [aria-current=page]")?.focus()
    /** 处理退出键。参数 event 为键盘事件，无返回值及异常。 */
    function dismiss(event: KeyboardEvent) { if (event.key === "Escape") close() }
    document.addEventListener("keydown", dismiss)
    wide.addEventListener("change", close)
    /** 归还焦点并移除监听。无参数、返回值及异常。 */
    return () => {
      document.removeEventListener("keydown", dismiss)
      wide.removeEventListener("change", close)
      trigger?.focus()
    }
  }, [open])
  return {open, button, close, toggle}
}

/** 格式化本地时间。参数 value 为 ISO 字符串或空值，返回本地时间字符串，非法日期降级为横线。 */
export function dateText(value?: string | null) {
  if (!value || !Number.isFinite(Date.parse(value))) return "—"
  return new Date(value).toLocaleString("zh-CN", {hour12: false})
}

/** 创建搜索条件。参数 fields 为键值记录，返回过滤空值后的 URL 编码字符串，无外抛异常。 */
export function params(fields: Record<string, string | number>) {
  const search = new URLSearchParams()
  for (const [name, value] of Object.entries(fields)) {
    if (String(value).trim()) search.set(name, String(value).trim())
  }
  return search.toString()
}
