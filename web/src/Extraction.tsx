import { useState, type FormEvent } from "react"
import { Check, RefreshCw, Sparkles, X } from "lucide-react"
import { api, ApiError } from "./api"
import { dateText, failure, useQuery, Waiting } from "./ReviewUI"

type Extraction = {
  id:string; draft_id:string; base_revision:number; base_version:number
  status:"running"|"pending"|"failed"|"rejected"|"accepted"|"stale"
  mode:string; model:string; scene:string; customer_script:string; recommended_reply:string
  confidence:number|null; evidence:string[]; error:string; attempt:number; can_retry:boolean
  reviewer:string|null; reason:string; updated_at:string; published_version:number|null
}
type List = { mode:"cli"|"appkey"|"offline"|"unavailable"; items:Extraction[] }
type Props = {
  id:string; revision:number; version:number; eligible:boolean; review:boolean; changed:boolean
  busy:boolean; editing:boolean; lock:(value:boolean)=>void; edit:(value:boolean)=>void
  refresh:(id:string,note:string)=>void; reload:()=>void
}
const modes:Record<string,string> = {cli:"本机模型",appkey:"外部模型",offline:"离线模式",unavailable:"模型不可用"}
const statuses = {running:"生成中",pending:"待复核",failed:"提炼失败",rejected:"已驳回",accepted:"已采纳",stale:"已过期"}

/** 显示模型元数据和来源原句。参数 item 为 Extraction 记录，返回证据节点，无异常。 */
function Evidence({item}:{item:Extraction}) {
  return <div className="stack">
    <div className="row">
      <small>原文 v{item.base_version} · 修订 {item.base_revision}</small>
      <small>{modes[item.mode] ?? item.mode} · {item.model || "未返回模型名"}</small>
      {item.confidence != null && <span className="tag">模型置信度 {(item.confidence*100).toFixed(1)}%</span>}
    </div>
    {item.evidence.length > 0 && <div className="rv-proof"><strong>引用原句</strong>
      {item.evidence.map(/** 呈现已脱敏原句。参数为字符串与数字序号，返回段落节点，无异常。 */
        (line,index)=><p key={index}>{line}</p>)}</div>}
    {item.error && <p className="error" role="alert">{item.error}</p>}
    {item.reviewer && <small>复核人 {item.reviewer} · {item.reason || "未附意见"}{item.published_version && " · v"+item.published_version}</small>}
  </div>
}

/** 展示提炼记录的不可编辑快照。参数 item 为 Extraction 记录，返回字段列表，无异常。 */
function Candidate({item}:{item:Extraction}) {
  return <dl className="kv">
    <dt>场景</dt><dd>{item.scene}</dd><dt>客户话术</dt><dd className="rv-text">{item.customer_script}</dd>
    <dt>推荐回复</dt><dd className="rv-text">{item.recommended_reply}</dd>
  </dl>
}

/** 按已发布会话修订号申请提炼并复核。参数 props 为 Props，返回内嵌工作区，接口异常在页面显示。 */
export function ExtractionPanel(props:Props) {
  const {id,revision,version,eligible,review,changed,busy,editing,lock,edit,refresh,reload} = props
  const path = "/api/conversations/"+encodeURIComponent(id)
  const rows = useQuery<List>(path+"/extractions")
  const [error,setError] = useState("")
  const [conflict,setConflict] = useState(false)
  const [submitting,setSubmitting] = useState("")
  const data = rows.data
  // 历史版本只作证据。即便服务端清理尚未完成，也不把旧修订的候选带入当前审核。
  const current = data?.items.find(/** 从同一会话筛选当前版本。参数为 Extraction，返回布尔值，无异常。 */
    item => item.draft_id===id && item.base_revision===revision && item.base_version===version)
  const pending = eligible && current?.status==="pending" ? current : undefined
  const enabled = data?.mode==="cli" || data?.mode==="appkey"
  const canStart = enabled && eligible && !changed && !editing && !busy && !conflict &&
    (!current || (current.can_retry && ["failed","running"].includes(current.status)))
  /** 保留本地修订，冲突时禁止再次提交过期内容。参数 cause 为未知错误，返回空，无异常。 */
  function failed(cause:unknown) {
    setError(failure(cause))
    setConflict(cause instanceof ApiError && cause.status===409)
  }
  /** 发起或重试外部提炼。无参数，返回 Promise<void>，失败显示在本区并允许重读服务端记录。 */
  async function extract() {
    if (!canStart) return
    lock(true); setSubmitting("extract"); setError("")
    try {
      const result = await api<Extraction>(path+"/extract",{method:"POST",body:JSON.stringify({revision})})
      if (result.status==="stale") { setConflict(true); setError("提炼期间来源已变化，请重新读取会话。") }
    } catch(cause) { failed(cause) }
    finally {
      // 响应断开时服务端仍可能已领取任务，必须重查后才允许下一次触发。
      rows.retry(); lock(false); setSubmitting("")
    }
  }
  /** 标记候选有本地修订，防止切换会话时静默丢失。无参数、返回值及异常。 */
  function modified() { edit(true) }
  /** 放弃本地改写并恢复模型候选。无参数、返回值及异常。 */
  function reset() { edit(false); if (!conflict) setError("") }
  /** 发送人工决定。参数 event 为 HTMLFormElement 提交事件，返回 Promise<void>，接口异常保留原编辑文本。 */
  async function decide(event:FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!pending || !review || busy || changed || conflict) return
    const button = (event.nativeEvent as SubmitEvent).submitter
    if (!(button instanceof HTMLButtonElement) || !["approve","reject"].includes(button.value)) return
    const action = button.value
    const form = new FormData(event.currentTarget)
    const reason = String(form.get("reason")??"").trim()
    const scene = String(form.get("scene")??"").trim()
    const customer_script = String(form.get("customer_script")??"").trim()
    const recommended_reply = String(form.get("recommended_reply")??"").trim()
    if (action==="reject" && !reason) { setError("请填写驳回原因。"); return }
    if (action==="approve" && (scene.length<2 || customer_script.length<3 || recommended_reply.length<3)) {
      setError("场景至少 2 字，客户话术和推荐回复各至少 3 字。"); return
    }
    // 驳回不提交编辑内容，审核人、置信度与来源始终由服务端绑定。
    const payload = action==="reject" ? {revision,action,reason} : {revision,action,reason,scene,customer_script,recommended_reply}
    lock(true); setSubmitting(action); setError("")
    try {
      const saved = await api<{index_status:string}>(path+"/extractions/"+encodeURIComponent(pending.id)+"/review",
        {method:"POST",body:JSON.stringify(payload)})
      edit(false)
      refresh(id,action==="reject"?"已驳回提炼候选。":saved.index_status==="failed"?"已采纳，索引构建失败，请重试。":"已采纳提炼结果，请核对当前生效版本。")
    } catch(cause) { failed(cause) }
    finally { lock(false); setSubmitting("") }
  }
  /** 呈现历史及异常记录。参数 item 为 Extraction，返回折叠节点或空值，无异常。 */
  function history(item:Extraction) {
    if (item.id===pending?.id) return null
    const obsolete = item.status==="pending" && item.id!==pending?.id
    return <details className="inset" key={item.id}><summary>v{item.base_version} · {obsolete?"已过期":statuses[item.status]} · 第 {item.attempt} 次 · {dateText(item.updated_at)}</summary>
      <div className="stack"><Evidence item={item}/>{item.recommended_reply && <Candidate item={item}/>}<small>提炼编号 {item.id}</small></div>
    </details>
  }
  return <section className="rv-extraction stack" aria-label="知识提炼">
    <div className="between"><h3><Sparkles size={17}/> 知识提炼</h3>
      <div className="actions">{data && <span className="badge info">{modes[data.mode]??data.mode}</span>}
        <button className="small" disabled={busy || editing} onClick={rows.retry}><RefreshCw/>刷新提炼记录</button></div></div>
    {error && <div className="notice danger between" role="alert"><span>{error}</span>
      <button className="small" disabled={busy} onClick={reload}>重新读取会话</button></div>}
    {!data ? <Waiting {...rows}/> : <>
      {!eligible ? <small>当前修订尚未发布，仅展示已有提炼记录。</small> :
        !enabled ? <small>本店尚未启用模型提炼。</small> : !pending && <div className="actions">
          <button disabled={!canStart} className="primary" onClick={extract}>
            {submitting==="extract"?"正在提炼…":current?.status==="running" && !current.can_retry?"提炼进行中":current?.can_retry || current?.status==="failed"?"重试提炼":"提炼知识"}
          </button>{changed && <small>请先处理未保存的草稿。</small>}</div>}
      {pending && <div className="inset stack" key={pending.id}>
        <div className="between"><strong>待复核候选</strong><small>{dateText(pending.updated_at)}</small></div>
        <Evidence item={pending}/>
        {review ? <form className="stack" onSubmit={decide} onChange={modified} onReset={reset}>
          <fieldset disabled={busy || changed} className="stack">
            <label className="field">提炼场景<input name="scene" defaultValue={pending.scene} maxLength={64}/></label>
            <label className="field">提炼客户话术<textarea name="customer_script" defaultValue={pending.customer_script} maxLength={600}/></label>
            <label className="field">提炼推荐回复<textarea name="recommended_reply" defaultValue={pending.recommended_reply} maxLength={1200}/></label>
            <label className="field">复核意见<textarea name="reason" maxLength={500} rows={2}/></label>
            <div className="form-actions"><button type="reset" disabled={!editing}>还原候选</button>
              <button type="submit" value="reject" className="danger" disabled={conflict}><X/>驳回候选</button>
              <button type="submit" value="approve" className="primary" disabled={conflict}><Check/>采纳并发布</button></div>
          </fieldset>
        </form> : <Candidate item={pending}/>}
      </div>}
      {current?.status==="failed" && <p className="notice danger" role="alert">{current.error || "提炼失败，请核对模型配置。"}</p>}
      {data.items.map(history)}
    </>}
  </section>
}
