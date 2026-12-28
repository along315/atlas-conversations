import { useRef, useState, type ChangeEvent, type FormEvent, type MouseEvent } from "react"
import { ArchiveX, ArrowRight, Check, CheckCheck, CircleSlash, ClipboardList, FileInput, History, Inbox, MessagesSquare, Plus, RefreshCw, Save, Search, ShieldCheck, ThumbsUp } from "lucide-react"
import { api, type User } from "./api"
import { dateText, Dialog, failure, Pages, params, useQuery, Waiting } from "./ReviewUI"
import { ExtractionPanel } from "./Extraction"
import { RawMessage } from "./ImportDesk"

const states = {
  pending: {name:"待审核", icon:Inbox, tone:"warning"},
  approved: {name:"已批准", icon:CheckCheck, tone:"success"},
  rejected: {name:"已驳回", icon:CircleSlash, tone:"danger"},
  revoked: {name:"已撤回", icon:ArchiveX, tone:"neutral"},
}
type Status = keyof typeof states
const labels: Record<string,string> = {extraction_adopt:"采纳提炼候选",extraction_reject:"驳回提炼候选",approve:"批准发布", reject:"驳回", revoke:"撤回", retry:"重试索引", save:"保存草稿", edit:"编辑草稿", preference:"偏好标注", import:"导入", ingest:"回流",publish:"发布生效",index_failed:"索引构建失败",superseded:"由新版本替换"}
const indexes: Record<string,string> = {ready:"已就绪",failed:"构建失败",none:"未建立",pending:"构建中"}
type Chat = {
  id:string; source:string; external_id:string; source_version:string; product_id:string; status:Status
  revision:number; version:number; published_version:number|null; question:string; answer:string; category:string
  quality:number; flags:string[]; messages:{role:string;content:string;raw_ids:string[]}[]; raw_ids:string[]
  reviewer:string|null; reason:string; updated_at:string; index_status:string; index_error:string; published_at:string|null
  history:{action:string;actor:string;at:string;revision:number;reason:string;version:number}[]
}
type Queue = {items:Chat[]; counts:Record<Status,number>; total:number; mode:string}
type Controls = {user:User; review:boolean; dirty:(value:boolean)=>void; lock:(value:boolean)=>void; busy:boolean; leave:()=>boolean}
type Desk = Controls & {initial:string; imports:()=>void}
type EditorProps = Controls & {chat:Chat; refresh:(id:string,note:string)=>void}
const limit = 12

/** 呈现当前工作副本状态。参数 status 为状态枚举，返回状态徽章，无异常。 */
function Badge({status}:{status:Status}) {
  return <span className={"badge "+states[status].tone}>{states[status].name}</span>
}

/** 组织队列、筛选和选中项回读。参数 props 为用户、权限、初始会话和工作台控制函数，返回审核页，无外抛异常。 */
export default function ReviewDesk(props:Desk) {
  const [filter,setFilter] = useState("")
  const [q,setQ] = useState("")
  const [offset,setOffset] = useState(0)
  const [pick,setPick] = useState(props.initial)
  const [epoch,setEpoch] = useState(0)
  const [notice,setNotice] = useState("")
  const [ingest,setIngest] = useState<string|null>(null)
  const capability = useQuery<{demo_enabled:boolean}>("/api/imports?limit=1")
  const queue = useQuery<Queue>("/api/conversations?"+params({status:filter,q,limit,offset}),epoch)
  // 默认定位本页可直接复核的完整问答，零命中时仍保留缺失轮次供人工补录。
  const ready = queue.data?.items.find(/** 识别完整的待审项。参数为会话，返回布尔值，无异常。 */
    item => item.status==="pending" && !!item.question && !!item.answer && !item.flags.length)
  const current = pick || ready?.id || queue.data?.items[0]?.id
  const detail = useQuery<Chat>(current ? "/api/conversations/"+encodeURIComponent(current) : null, epoch)
  const panel = useRef<HTMLElement>(null)
  /** 更新列表并按稳定标识读取服务端版本。参数 id、note 分别为字符串主键和结果提示，无返回值及异常。 */
  function refresh(id:string, note:string) {
    props.dirty(false)
    setIngest(null)
    setNotice(note)
    setPick(id)
    setEpoch(epoch+1)
    // 状态流转后切回完整队列，避免将已批准记录误算作待审。
    if (note) { setFilter(""); setQ(""); setOffset(0) }
  }
  /** 刷新列表。无参数、返回值及异常。 */
  function reload() { if (props.leave()) refresh(current ?? "","") }
  /** 切换当前筛选页。参数 value 为数字偏移量，无返回值及异常。 */
  function move(value:number) { if (props.leave()) {setOffset(value); setPick(""); setNotice("")} }
  /** 切换状态过滤。参数 event 为筛选按钮点击事件，无返回值及异常。 */
  function changeStatus(event:MouseEvent<HTMLButtonElement>) {
    if (!props.leave()) return
    const value = event.currentTarget.value
    setFilter(filter===value?"":value)
    moveAfterGuard()
  }
  /** 在用户同意离开后重置到第一页。无参数、返回值及异常。 */
  function moveAfterGuard() { setOffset(0); setPick(""); setNotice("") }
  /** 提交检索词。参数 event 为搜索表单事件，无返回值及异常。 */
  function search(event:FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!props.leave()) return
    setQ(String(new FormData(event.currentTarget).get("q")).trim())
    moveAfterGuard()
  }
  /** 打开会话详情。参数 event 为队列按钮点击事件，无返回值及异常。 */
  function select(event:MouseEvent<HTMLButtonElement>) {
    const id = event.currentTarget.value
    if (id!==current && !props.leave()) return
    setPick(id)
    setNotice("")
    if (matchMedia("(max-width: 800px)").matches) panel.current?.scrollIntoView({block:"start"})
  }
  /** 开启回流登记。无参数、返回值及异常。 */
  function startIngest() {
    if (!props.leave()) return
    // 仅演示环境允许从选中会话带入商品。正式空店必须明确录入，不能沿用上一次选中项。
    const initialProduct = capability.data?.demo_enabled === true ? detail.data?.product_id ?? "" : ""
    if (current) refresh(current,"")
    setIngest(initialProduct)
  }
  /** 关闭回流登记。无参数、返回值及异常。 */
  function closeIngest() { setIngest(null) }
  return <>
    <div className="page-head">
      <div><h1>审核工作台</h1><p>核对脱敏对话，编辑可供咨询与训练使用的问答。</p></div>
      <div className="actions"><button disabled={props.busy} onClick={startIngest}><Plus/>登记回流</button><button disabled={props.busy} className="primary" onClick={props.imports}><FileInput/>导入对话</button></div>
    </div>
    <div className="review-metrics" aria-label="按审核状态筛选">
      {(Object.keys(states) as Status[]).map(/** 渲染队列筛选。参数为状态键，返回带计数的按钮，无异常。 */
        key => {
          const {name,icon:Icon,tone} = states[key]
          return <button key={key} value={key} disabled={props.busy} aria-pressed={filter===key} onClick={changeStatus}>
            <span className={"badge "+tone}><Icon/></span><span>{name}</span><strong>{queue.data?.counts[key] ?? "—"}</strong>
          </button>
        })}
    </div>
    {notice && <div role="status" className="notice info">{notice}</div>}
    <div className="review-layout">
      <section className="panel rv-queue">
        <div className="panel-head"><h2>会话队列 <small>{queue.data?.total ?? "…"}</small></h2><button className="icon-btn" disabled={props.busy} aria-label="刷新队列" onClick={reload}><RefreshCw/></button></div>
        <form onSubmit={search} className="row rv-search" key={q}>
          <div className="search"><Search/><input name="q" maxLength={128} aria-label="搜索问答" defaultValue={q} type="search" placeholder="搜索问答"/></div>
          <button className="small" disabled={props.busy}>搜索</button>
        </form>
        {filter && <button className="link" onClick={changeStatus} value="">全部状态</button>}
        {!queue.data ? <Waiting {...queue}/> : <>
          <div className="rv-items">
            {queue.data.items.map(/** 呈现会话摘要。参数 item 为会话，返回选择按钮，无异常。 */
              item => <button key={item.id} className="rv-item" value={item.id} aria-pressed={item.id===current} disabled={props.busy} onClick={select}>
                <span className="between"><small>{item.source} · {item.category}</small><Badge status={item.status}/></span>
                <strong>{item.question}</strong><span className="truncate muted">{item.answer}</span>
                <small className="between"><span>{item.product_id}</span><span>质量 {item.quality}</span></small>
              </button>)}
            {!queue.data.items.length && <div className="empty">当前条件下没有会话</div>}
          </div>
          <Pages offset={offset} limit={limit} total={queue.data.total} move={move}/>
          <small className="rv-mode">索引模式 · {queue.data.mode==="local"?"本地":queue.data.mode}</small>
        </>}
      </section>
      <section className="panel rv-editor" ref={panel} id="review-editor">
        {!current ? <div className="empty"><ClipboardList/>请选择会话或导入新数据</div> :
          !detail.data ? <Waiting {...detail}/> : <Editor {...props} key={detail.data.id+":"+detail.data.revision} chat={detail.data} refresh={refresh}/>}
      </section>
    </div>
    {ingest!==null && <Ingest initialProduct={ingest} close={closeIngest} refresh={refresh}/>}
  </>
}

/** 显示回流表单。参数为可选预填商品字符串、关闭和回读函数，返回对话框，请求失败保留表单并显示中文错误。 */
function Ingest({initialProduct,close,refresh}:{initialProduct:string;close:()=>void;refresh:EditorProps["refresh"]}) {
  const [saving,setSaving] = useState(false)
  const [error,setError] = useState("")
  /** 以来源、编号、版本提交。参数 event 为表单事件，返回空任务，异常在弹窗内处理。 */
  async function submit(event:FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (saving) return
    const form = new FormData(event.currentTarget)
    if (!String(form.get("question")).trim()) form.delete("question")
    setSaving(true)
    try {
      const data = await api<{id:string;duplicate:boolean}>("/api/ingest",{method:"POST",body:JSON.stringify(Object.fromEntries(form))})
      refresh(data.id,data.duplicate?"该来源版本已登记，已打开原会话。":"回流内容已进入待审区。")
    } catch(cause) { setError(failure(cause)) }
    finally { setSaving(false) }
  }
  return <Dialog title="登记回流" close={close} locked={saving}>
    <form className="form-grid" onSubmit={submit}>
      <label className="field">来源<select name="source"><option value="manual">人工录入</option><option value="P06">P06 · 咨询反馈</option><option value="P08">P08 · 素材</option><option value="P09">P09 · 转写</option></select></label>
      <label className="field">商品编码<input name="product_id" defaultValue={initialProduct} maxLength={80} pattern="[A-Za-z0-9_:\x2D]{1,80}" required/></label>
      <label className="field">来源编号<input name="external_id" maxLength={180} required/></label><label className="field">来源版本<input name="version" maxLength={64} defaultValue="1" required/></label>
      <label className="field full">问题（选填）<input name="question" maxLength={4000}/></label>
      <label className="field full">回流内容<textarea name="text" maxLength={5000} rows={5} required/></label>
      {error && <p className="error full" role="alert">{error}</p>}
      <div className="form-actions full"><button className="primary" disabled={saving}>{saving?"正在提交…":"提交待审"}</button></div>
    </form>
  </Dialog>
}

/** 保留原始轮次，人工修订仅修改问答。参数为已加载会话、角色及回读控制函数，返回编辑器，错误就地展示。 */
function Editor({chat,user,review,busy,lock,refresh,dirty,leave}:EditorProps) {
  const [draft,setDraft] = useState({question:chat.question,answer:chat.answer,category:chat.category})
  const [action,setAction] = useState("")
  const [error,setError] = useState("")
  const [raw,setRaw] = useState("")
  const [candidateEditing,setCandidateEditing] = useState(false)
  const [snapshot,setSnapshot] = useState(false)
  const published = useQuery<{question:string;recommended_reply:string;version:number;reviewer:string;published_at:string;model:string;chunk_id:string}>(
    snapshot ? "/api/knowledge/"+encodeURIComponent(chat.id) : null)
  const changed = draft.question!==chat.question || draft.answer!==chat.answer || draft.category!==chat.category
  const path = "/api/conversations/"+encodeURIComponent(chat.id)
  /** 同步编辑值和离开保护。参数 event 为文本控件变更事件，无返回值及异常。 */
  function update(event:ChangeEvent<HTMLInputElement|HTMLTextAreaElement>) {
    const next = {...draft,[event.target.name]:event.target.value}
    setDraft(next)
    dirty(next.question!==chat.question || next.answer!==chat.answer || next.category!==chat.category)
  }
  /** 互斥管理原稿与提炼候选的编辑状态。参数 value 为布尔值，无返回值及异常。 */
  function editCandidate(value:boolean) {setCandidateEditing(value); dirty(value || changed)}
  /** 开启审核决定弹窗。参数 event 为按钮事件，无返回值及异常。 */
  function decide(event:MouseEvent<HTMLButtonElement>) { setAction(event.currentTarget.value); setError("") }
  /** 结束审核决定。无参数、返回值及异常。 */
  function cancel() { setAction(""); setError("") }
  /** 读取受限原文。参数 event 为带原始编号的按钮事件，无返回值及异常。 */
  function viewRaw(event:MouseEvent<HTMLButtonElement>) { setRaw(event.currentTarget.value) }
  /** 清除原文引用。无参数、返回值及异常。 */
  function closeRaw() { setRaw("") }
  /** 按需核对对外生效的独立快照。无参数、返回值及异常。 */
  function viewPublished() {setSnapshot(true)}
  /** 丢弃快照，避免再次打开时沿用旧版本。无参数、返回值及异常。 */
  function hidePublished() {setSnapshot(false);published.retry()}
  /** 冲突后由操作者确认再读取新版本。无参数、返回值及异常。 */
  function reload() { if (leave()) refresh(chat.id,"") }
  /** 保存或审核。参数 event 为表单提交事件，返回空任务。捕获版本冲突及网络错误并保留本地输入。 */
  async function submit(event:FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy || candidateEditing) return
    const reason = String(new FormData(event.currentTarget).get("reason")??"").trim()
    const preference = action==="preference"
    if (["reject","revoke","preference"].includes(action) && !reason) {setError("请填写完整内容。");return}
    const url = !action ? path : path+(preference?"/preference":"/review")
    // 偏好绑定已发布版本，编辑及审核绑定工作副本的并发修订号。
    const payload = preference ? {version:chat.published_version,rejected:reason} :
      action ? {revision:chat.revision,action,reason} : {revision:chat.revision,...draft}
    lock(true)
    setError("")
    try {
      const saved = await api<Chat>(url,{method:action?"POST":"PUT",body:JSON.stringify(payload)})
      const note = saved.index_status==="failed" && !preference ? "审核已记录，索引构建失败，请重试。" :
        ({approve:"已批准，生效版本见下方索引状态。",revoke:"已撤回，后续检索与导出不再包含该版本。",reject:"已驳回该工作副本。",retry:"已重新提交索引。",preference:"已记录人工偏好。"} as Record<string,string>)[action] ?? "草稿已保存，等待审核。"
      refresh(chat.id,note)
    } catch(cause) {setError(failure(cause))}
    finally {lock(false)}
  }
  return <>
    <div className="panel-head">
      <div><h2><MessagesSquare/>问答审核 <Badge status={chat.status}/></h2>
        <p>{chat.source} · {chat.product_id} · 修订 {chat.revision}{chat.version>0 && " · 最近批准 v"+chat.version}</p>
      </div>
      <div className="row"><div><small>质量分</small><div className="rv-score"><strong>{chat.quality}</strong> / 100</div></div>
        <div className="rv-meter"><div className="progress"><i style={{width:chat.quality+"%"}}/></div></div>
      </div>
    </div>
    <div className="rv-published between"><span><ShieldCheck size={16}/> {chat.published_version ? "生效版本 v"+chat.published_version : "暂无生效版本"}</span>
      <small>当前稿索引{indexes[chat.index_status] ?? chat.index_status} {chat.published_version && " · "+dateText(chat.published_at)}</small>
      {chat.published_version && <button className="link small" onClick={viewPublished}>核对生效版</button>}
    </div>
    {chat.index_error && <p className="notice danger">{chat.index_error}</p>}
    {chat.reason && <p className="notice warning">审核意见　{chat.reason}</p>}
    <div className="diff-grid rv-diff">
      <div>
        <div className="between"><h3>脱敏对话</h3><small>{chat.messages.length} 条 · {chat.raw_ids.length} 个引用</small></div>
        <div className="rv-thread">
          {chat.messages.map(/** 还原合并后的对话。参数为消息和数字下标，返回带引用的气泡，无异常。 */
            (message,index) => <div key={index} className={"rv-turn "+message.role}>
              <small>{message.role==="assistant"?"客服":"客户"}</small>
              <p>{message.content.split(/(\[(?:密钥|证件|银行卡|手机|邮箱|价格|已脱敏|已隐藏)\])/g).map(
                /** 标亮脱敏位置。参数为分割字符串及其序号，返回文字或标记，无异常。 */
                (chunk,i)=> i%2 ? <mark key={i}>{chunk}</mark>:chunk)}</p>
              {message.raw_ids.map(/** 绑定原消息。参数为字符串编号，返回受权按钮或编号，无异常。 */
                id=> user.role==="admin" ? <button className="link small" key={id} value={id} onClick={viewRaw}>查看原文 · {id.slice(0,8)}</button> : <small key={id} title={id}> #{id.slice(0,8)} </small>)}
            </div>)}
          {!chat.messages.length && <small>该来源没有原始轮次。</small>}
        </div>
        {chat.flags.length>0 && <div className="actions">{chat.flags.map(/** 展示风险标签。参数为字符串，返回徽章，无异常。 */
          flag=><mark key={flag}>{flag}</mark>)}</div>}
      </div>
      <form className="stack" id="rv-save" onSubmit={submit}>
        <div className="between"><h3>知识问答</h3>{changed && <span className="badge warning">未保存</span>}</div>
        <label>场景分类<input required name="category" maxLength={64} value={draft.category} disabled={busy || candidateEditing} onChange={update}/></label>
        <label>客户问题<textarea rows={2} name="question" maxLength={4000} value={draft.question} required disabled={busy || candidateEditing} onChange={update}/></label>
        <label>推荐回复<textarea rows={4} name="answer" maxLength={5000} value={draft.answer} required disabled={busy || candidateEditing} onChange={update}/></label>
      </form>
    </div>
    {error && !action && <div role="alert" className="notice danger">{error}<button className="small" onClick={reload}>读取最新版本</button></div>}
    <div className="rv-decisions actions">
      <button form="rv-save" disabled={candidateEditing || (!changed && !["rejected","revoked"].includes(chat.status)) || busy}><Save/>保存草稿</button>
      {review && !changed && !candidateEditing && <>
        {(chat.published_version || ["pending","failed"].includes(chat.index_status)) && <button className="danger" value="revoke" disabled={busy} onClick={decide}>撤回</button>}
        {chat.status==="approved" && chat.published_version===chat.version && <button value="preference" disabled={busy} onClick={decide}><ThumbsUp/>偏好标注</button>}
        {chat.status==="pending" && <>
          <button className="danger" value="reject" disabled={busy} onClick={decide}>驳回</button>
          <button className="primary" value="approve" disabled={busy || !chat.question || !chat.answer} onClick={decide}><Check/>批准发布</button>
        </>}
        {["failed","pending"].includes(chat.index_status) && <button className="primary" value="retry" disabled={busy} onClick={decide}><RefreshCw/>重试索引</button>}
      </>}
    </div>
    {chat.version>0 && <ExtractionPanel id={chat.id} revision={chat.revision} version={chat.version}
      eligible={chat.status==="approved" && chat.index_status==="ready" && chat.published_version===chat.version}
      review={review} busy={busy} changed={changed} editing={candidateEditing} edit={editCandidate}
      lock={lock} reload={reload} refresh={refresh}/>}
    <details className="rv-history"><summary><History size={16}/> 来源与审核记录 · {chat.history.length}</summary>
      <dl className="kv">
        <dt>会话编号</dt><dd className="mono">{chat.id}</dd>
        <dt>来源版本</dt><dd>{chat.external_id} · v{chat.source_version}</dd>
        <dt>更新时间</dt><dd>{dateText(chat.updated_at)}</dd>
        <dt>审核人</dt><dd>{chat.reviewer || "—"}</dd>
      </dl>
      <ol className="timeline">{chat.history.map(/** 呈现历史决策。参数为一条审核记录，返回时间轴节点，无异常。 */
        item=><li key={item.revision}><strong>{labels[item.action] ?? item.action} · 修订 {item.revision} {item.version>0 && " · v"+item.version}</strong>
          <time>{dateText(item.at)} · {item.actor}</time>{item.reason && <p>{item.reason}</p>}</li>)}</ol>
    </details>
    {action && <Dialog title={labels[action]} close={cancel} locked={busy}>
      <form className="stack" onSubmit={submit}>
        <div className="inset"><strong>{chat.question}</strong><p>{chat.answer}</p></div>
        {action==="revoke" && <p>{chat.published_version?"撤回生效版本 v"+chat.published_version:"取消当前索引任务"}</p>}
        {action!=="retry" && <label>{action==="preference"?"较差回复":action==="approve"?"审核意见（选填）":"原因"}
          <textarea name="reason" maxLength={action==="preference"?4000:500} required={action!=="approve"} rows={3}/></label>}
        {error && <div role="alert" className="notice danger">{error}<button type="button" className="small" onClick={reload}>读取最新版本</button></div>}
        <div className="form-actions"><button type="button" onClick={cancel} disabled={busy}>取消</button>
          <button className={["reject","revoke"].includes(action)?"primary danger":"primary"} disabled={busy}>{busy?"处理中…":"确认"+labels[action]}<ArrowRight/></button></div>
      </form>
    </Dialog>}
    {raw && <RawMessage id={raw} close={closeRaw}/>}
    {snapshot && <Dialog title="当前生效版" close={hidePublished}>
      {!published.data ? <Waiting {...published}/> : <div className="stack">
        <h3>v{published.data.version} · {published.data.question}</h3>
        <p className="inset rv-text">{published.data.recommended_reply}</p>
        <dl className="kv"><dt>发布时间</dt><dd>{dateText(published.data.published_at)}</dd><dt>审核人</dt><dd>{published.data.reviewer}</dd>
          <dt>向量模型</dt><dd>{published.data.model}</dd><dt>片段编号</dt><dd>{published.data.chunk_id}</dd></dl>
      </div>}
    </Dialog>}
  </>
}
