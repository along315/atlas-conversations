import { useState, type FormEvent, type MouseEvent } from "react"
import { Database, RefreshCw, RotateCcw } from "lucide-react"
import { api } from "./api"
import { dateText, failure, useQuery, Waiting } from "./ReviewUI"

type Mode = "local" | "ollama" | "dashscope"
type Space = {
  revision:number; mode:Mode; model:string; dimension:number; target_mode:Mode|null
  total:number; remaining:number; failed:number; expired:number; running:boolean
  error:string; updated_at:string|null
}
type Retry = {processed:number; ready:number; failed:number; items:{id:string;status:string;error:string}[]}
type Props = {review:boolean; inspect:(id:string)=>void; busy:boolean; lock:(value:boolean)=>void}
const modes = {local:"本地规则",ollama:"Ollama 本机模型",dashscope:"DashScope 外部模型"}

/** 查看当前店铺索引覆盖情况，按用户操作逐批修复。参数 Props 为审核权限、会话定位、忙状态和锁定回调，返回页面，接口异常在页面内显示。 */
export default function IndexDesk({review,inspect,busy,lock}:Props) {
  const state = useQuery<Space>("/api/index")
  const space = state.data
  const [notice,report] = useState("")
  const [error,fail] = useState("")
  const [retried,record] = useState<Retry>()
  const [target,select] = useState<Mode>()
  const selected = target ?? space?.target_mode ?? space?.mode
  /** 提交单批重建或失败稿件重试。参数 event 为表单事件，返回 Promise<void>，接口错误保留并回读最新修订。 */
  async function submit(event:FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!review || !space || space.running || busy || !selected) return
    const form = new FormData(event.currentTarget)
    const limit = Number(form.get("limit"))
    const rebuild = form.get("task")==="rebuild"
    lock(true); report(""); fail(""); record(undefined)
    try {
      // 重建和稿件重试使用不同修订语义，不能由浏览器循环追赶或自动发起外部调用。
      if (rebuild) {
        const result = await api<Space & {processed:number}>("/api/index/rebuild",{
          method:"POST",body:JSON.stringify({revision:space.revision,mode:selected,limit}),
        })
        report("本批写入 "+result.processed+" 个片段，剩余 "+result.remaining+" 个。")
      } else {
        const result = await api<Retry>("/api/index/retry",{method:"POST",body:JSON.stringify({limit})})
        record(result)
        report("已重试 "+result.processed+" 条，完成 "+result.ready+" 条，失败 "+result.failed+" 条。")
      }
    } catch (cause) { fail(failure(cause)) }
    finally { select(undefined); state.retry(); lock(false) }
  }
  /** 打开具体稿件供单独定位。参数 event 为按钮点击事件，无返回值及异常。 */
  function open(event:MouseEvent<HTMLButtonElement>) { inspect(event.currentTarget.value) }
  /** 仅切换本地选择的目标空间。参数 event 为选择框变更事件，无返回值及异常。 */
  function choose(event:React.ChangeEvent<HTMLSelectElement>) { select(event.target.value as Mode) }
  /** 清除上次批次提示后重读服务端。无参数、返回值及异常。 */
  function refresh() { select(undefined); report(""); fail(""); record(undefined); state.retry() }
  return <>
    <div className="page-head"><div><h1>索引维护</h1><p>核对生效空间，分批补齐片段或恢复未完成的发布。</p></div>
      <button disabled={busy || !space} onClick={refresh}><RefreshCw/>刷新状态</button></div>
    {notice && <p className="notice" role="status">{notice}</p>}
    {error && <p className="notice danger" role="alert">{error}</p>}
    {!space ? <Waiting {...state}/> : <>
      <section className="panel stack"><div className="between"><h2><Database/> {modes[space.mode]} · {space.model}</h2>
        <span className="badge info">{space.dimension} 维 · 修订 {space.revision}</span></div>
        <dl className="kv"><dt>生效片段</dt><dd>{space.total} 个</dd>
          <dt>待补片段</dt><dd>{space.remaining} 个 · {modes[space.target_mode ?? space.mode]}</dd>
          <dt>重建状态</dt><dd>{space.running?"处理中":space.target_mode?"等待续建":"空闲"}</dd>
          <dt>索引失败</dt><dd>{space.failed} 条</dd><dt>租约过期</dt><dd>{space.expired} 条</dd>
          {space.updated_at && <><dt>最后更新</dt><dd>{dateText(space.updated_at)}</dd></>}</dl>
        {space.error && <p role="alert" className="notice danger">{space.error}</p>}
      </section>
      {review && <div className="split">
        <form className="panel stack" onSubmit={submit}>
          <h2>重建索引</h2><input type="hidden" name="task" value="rebuild"/>
          <label className="field">目标空间<select value={selected} onChange={choose} disabled={busy || space.running}>
            <option value="local">{modes.local}</option><option value="ollama">{modes.ollama}</option><option value="dashscope">{modes.dashscope}</option>
          </select></label>
          <label className="field">每批片段数<input type="number" name="limit" min="1" max="10" required defaultValue={8} disabled={busy}/></label>
          {selected==="dashscope" && <label><input type="checkbox" required disabled={busy}/> 允许本批调用外部模型，可能产生费用</label>}
          <button className="primary" disabled={busy || space.running || (!space.target_mode && selected===space.mode && !space.remaining)}>
            <RefreshCw/>{space.target_mode && selected===space.target_mode?"续建一批":"重建一批"}</button>
        </form>
        <form className="panel stack" onSubmit={submit}>
          <h2>恢复发布</h2><input type="hidden" name="task" value="retry"/>
          <p>使用当前生效空间重试已批准且索引失败或租约过期的稿件。</p>
          <label className="field">每批稿件数<input type="number" name="limit" min="1" max="10" required defaultValue={5} disabled={busy}/></label>
          {space.mode==="dashscope" && <label><input type="checkbox" required disabled={busy}/> 允许本批调用外部模型，可能产生费用</label>}
          <button disabled={busy || space.running || !(space.failed+space.expired)}><RotateCcw/>重试一批</button>
        </form>
      </div>}
      {retried && retried.items.length>0 && <section className="panel stack"><h2>本批重试结果</h2>
        {retried.items.map(/** 根据实际状态展示每条重试结果。参数为重试记录，返回可回查的会话行，无异常。 */
          item=><div className="between" key={item.id}><button className="link" onClick={open} value={item.id} disabled={busy}>{item.id}</button>
            <span>{item.status==="ready"?"已生效":item.error || item.status}</span></div>)}</section>}
    </>}
  </>
}
