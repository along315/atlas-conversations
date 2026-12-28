import { useState, type ChangeEvent, type FormEvent, type MouseEvent } from "react"
import { ArrowRight, Database, FileUp, History, ShieldCheck } from "lucide-react"
import { api } from "./api"
import { dateText, Dialog, failure, Pages, useQuery, Waiting } from "./ReviewUI"

type Batch = {id:string; read:number; inserted:number; duplicates:number; filtered:number; created:number; at:string}
type Line = {id:string; shard:string; source_id:string; conversation:string; sender:string; timestamp:number; text:string; action:string; reason:string; category?:string; level?:number; flags:string[]; raw_id:string}
type ImportProps = {admin:boolean; inspect:(id?:string)=>void; lock:(value:boolean)=>void; busy:boolean}
const actions:Record<string,string> = {keep:"保留",redact:"脱敏",drop:"过滤",duplicate:"重复",review:"待复核"}
const tones:Record<string,string> = {keep:"success",redact:"info",drop:"danger",duplicate:"neutral",review:"warning"}
const shards = ["MSG0.db","MSG1.db","MSG2.db","MSG3.db","MSG4.db","MSG5.db","MicroMsg.db"]

/** 仅在管理员打开时加载原消息。参数为原始主键字符串及关闭函数，返回对照对话框，接口错误支持重试。 */
export function RawMessage({id,close,cleaned}:{id:string;close:()=>void;cleaned?:string}) {
  const result = useQuery<Pick<Line,"shard"|"source_id"|"timestamp"|"text">>("/api/raw/"+encodeURIComponent(id))
  const row = result.data
  return <Dialog title="原始消息 · 仅管理员" close={close}>{!row?<Waiting {...result}/>:
    <div className="stack"><small>{row.shard} · #{row.source_id} · {new Date(row.timestamp*1000).toLocaleString("zh-CN")}</small>
      <div className={cleaned!==undefined?"diff-grid":"stack"}><div className="inset"><h3>原文</h3><p className="rv-text">{row.text || "空消息"}</p></div>
        {cleaned!==undefined && <div className="inset"><h3>清洗结果</h3><p className="rv-text"><mark>{cleaned || "已过滤"}</mark></p></div>}</div>
    </div>}</Dialog>
}

/** 处理合成样本与 SQLite 文件导入。参数为管理员标志、跳转及写入锁，返回批次工作台。提交失败保留输入。 */
export default function ImportDesk({admin,inspect,busy,lock}:ImportProps) {
  const [uploadSelected,setUpload] = useState(false)
  const [epoch,setEpoch] = useState(0)
  const [selected,setSelected] = useState("")
  const [error,setError] = useState("")
  const [offset,setOffset] = useState(0)
  const [files,setFiles] = useState<File[]>([])
  const [fileError,setFileError] = useState("")
  const batches = useQuery<{items:Batch[];demo_enabled:boolean}>("/api/imports?limit=31&offset="+offset,epoch)
  // 尚未收到能力声明时只呈现上传路径，避免在正式库或请求失败时短暂展示样本入口。
  const demoEnabled = batches.data?.demo_enabled === true
  const upload = uploadSelected || !demoEnabled
  const id = selected || batches.data?.items[0]?.id
  const detail = useQuery<Batch & {items:Line[]}>(id?"/api/imports/"+encodeURIComponent(id):null,epoch)
  /** 切换文件或样本来源。参数 event 为按钮点击事件，无返回值及异常。 */
  function changeMode(event:MouseEvent<HTMLButtonElement>) {
    const next = event.currentTarget.value==="sqlite"
    if (!next) {setFiles([]);setFileError("")}
    setUpload(next)
    setError("")
  }
  /** 预检文件名和单库体积，不解析浏览器内的原始消息。参数 event 为文件变更事件，无返回值及异常。 */
  function preview(event:ChangeEvent<HTMLInputElement>) {
    const selectedFiles = Array.from(event.currentTarget.files??[])
    setFiles(selectedFiles)
    setError("")
    setFileError("")
    const names = new Set<string>()
    for (const file of selectedFiles) {
      if (!shards.includes(file.name) || names.has(file.name)) {setFileError("分库文件名不匹配或重复。");return}
      if (!file.size || file.size>2*1024*1024) {setFileError("分库不能为空，单个文件最大 2 MiB。");return}
      names.add(file.name)
    }
    if (names.size!==shards.length) setFileError("请选择完整的七个分库。")
  }
  /** 查阅更早的批次。无参数、返回值及异常。 */
  function older() {setOffset(offset+30);setSelected("")}
  /** 查阅更新的批次。无参数、返回值及异常。 */
  function newer() {setOffset(Math.max(0,offset-30));setSelected("")}
  /** 切换历史批次。参数 event 为选择框事件，无返回值及异常。 */
  function select(event:ChangeEvent<HTMLSelectElement>) {setSelected(event.target.value)}
  /** 返回审核队列。无参数、返回值及异常。 */
  function back() {inspect()}
  /** 提交带时间范围的批次。参数 event 为表单事件，返回空任务，数据格式或网络异常就地反馈。 */
  async function submit(event:FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    const range:Record<string,number> = {}
    for (const field of ["start","end"]) {
      const input = data.get(field)
      // 浏览器本地时间转成接口约定的 Unix 整秒，空端点由服务端补足。
      if (input) {
        range[field] = Math.floor(Date.parse(String(input))/1000)
        data.set(field,String(range[field]))
      } else data.delete(field)
    }
    if (range.start>range.end) {setError("结束时间不能早于开始时间。");return}
    if (upload && (fileError || data.getAll("files").length!==7)) {setError("请一次选择全部七个分库文件。");return}
    lock(true)
    setError("")
    try {
      const result = await api<Batch>("/api/imports/"+(upload?"sqlite":"demo"),{method:"POST",body:upload?data:JSON.stringify(range)})
      setSelected(result.id)
      setOffset(0)
      setEpoch(epoch+1)
    } catch(cause) {setError(failure(cause))}
    finally {lock(false)}
  }
  return <>
    <div className="page-head"><div><h1>导入清洗</h1><p>逐条检查九级过滤结果。相邻消息间隔超过 300 秒时拆分为新会话段。</p></div>
      <button disabled={busy} onClick={back}>进入审核队列<ArrowRight/></button></div>
    <section className="panel stack">
      <div className="panel-head"><h2><Database/>数据来源</h2><div className="segmented">
        {demoEnabled && <button disabled={busy} className={!upload?"active":""} value="demo" aria-pressed={!upload} onClick={changeMode}>合成样本</button>}
        <button disabled={busy} className={upload?"active":""} value="sqlite" aria-pressed={upload} onClick={changeMode}>上传分库</button>
      </div></div>
      <form onSubmit={submit} className="stack">
        {upload && <>
          <label className="field">商品编码<input name="product_id" required maxLength={80} pattern="[A-Za-z0-9_:\x2D]{1,80}" disabled={busy}/></label>
          <label>MSG0.db 至 MSG5.db 和 MicroMsg.db<input name="files" type="file" multiple required accept=".db" disabled={busy} onChange={preview}/></label>
          <div className="actions">{shards.map(/** 核对七库覆盖情况。参数为期望文件名字符串，返回就绪标记，无异常。 */
            name=>{
              const file = files.find(/** 匹配用户选择的文件。参数为浏览器文件，返回布尔值，无异常。 */
                entry=>entry.name===name)
              return <span key={name} className={"badge "+(file?"success":"neutral")}>{name} · {file?Math.ceil(file.size/1024)+" KiB":"未选择"}</span>
            })}</div>
        </>}
        <div className="toolbar">
          <label className="field">开始时间（含）<input type="datetime-local" name="start" step="1"/></label>
          <label className="field">结束时间（含）<input type="datetime-local" name="end" step="1"/></label>
          <button className="primary" disabled={busy || !!fileError}><FileUp/>{busy?"正在导入…":upload?"上传并清洗":"导入合成样本"}</button>
        </div>
        <small>本地时间，留空读取全部。{upload?"请按商品分批上传已获授权的分库文件。":"仅使用授权的合成数据。"}</small>
        {(fileError || error) && <p className="error" role="alert">{fileError || error}</p>}
      </form>
    </section>
    <section className="panel stack">
      <div className="panel-head"><h2><History/>清洗批次</h2>
        <div className="actions">
        {offset>0 && <button className="small" disabled={busy} onClick={newer}>较新批次</button>}
        {batches.data?.items.length ? <select aria-label="历史批次" className="rv-batches" value={id} onChange={select} disabled={busy}>
          {batches.data.items.slice(0,30).map(/** 显示批次。参数为批次对象，返回选项，无异常。 */
            batch=><option value={batch.id} key={batch.id}>{dateText(batch.at)} · {batch.id.slice(0,8)}</option>)}</select> : null}
        {batches.data && batches.data.items.length>30 && <button className="small" disabled={busy} onClick={older}>更早批次</button>}
        </div>
      </div>
      {!batches.data ? <Waiting {...batches}/> : !id ? <div className="empty">导入后可查看批次与逐条判定</div> :
        !detail.data ? <Waiting {...detail}/> : <BatchTable key={id} data={detail.data} admin={admin}/>}
    </section>
  </>
}

/** 对单批次进行本地过滤和分页。参数为批次、清洗行及管理员权限，返回清洗表与按需对照窗，无异常。 */
function BatchTable({data,admin}:{data:Batch & {items:Line[]};admin:boolean}) {
  const [filter,setFilter] = useState("")
  const [offset,setOffset] = useState(0)
  const [category,setCategory] = useState("")
  const [original,setOriginal] = useState<Line>()
  const limit = 20
  const rows = data.items.filter(/** 按当前操作筛选。参数为清洗行，返回布尔值，无异常。 */
    row=>(!filter||row.action===filter) && (!category || row.category===category))
  const categories = new Set<string>()
  for (const row of data.items) if (row.category) categories.add(row.category)
  /** 选择规则分类后重新从首行定位。参数 event 为 HTMLSelectElement 变更事件，无返回值及异常。 */
  function byCategory(event:ChangeEvent<HTMLSelectElement>) {setOffset(0);setCategory(event.target.value)}
  /** 查看有权读取的单条原文。参数 event 为行按钮事件，无返回值及异常。 */
  function raw(event:MouseEvent<HTMLButtonElement>) {setOriginal(rows[Number(event.currentTarget.value)])}
  /** 关闭原文。无参数、返回值及异常。 */
  function close() {setOriginal(undefined)}
  /** 重置分页以展示新筛选。参数 event 为选择框变更事件，无返回值及异常。 */
  function change(event:ChangeEvent<HTMLSelectElement>) {setOffset(0);setFilter(event.target.value)}
  return <>
    <div className="rv-batch-counts inset" role="status">
      <span>读取<strong>{data.read}</strong></span><span>新增原始消息<strong>{data.inserted}</strong></span>
      <span>重复<strong>{data.duplicates}</strong></span><span>过滤<strong>{data.filtered}</strong></span><span>新建会话段<strong>{data.created}</strong></span>
    </div>
    <div className="between"><h3><ShieldCheck size={17}/> 清洗明细 · {rows.length}</h3>
      <div className="actions">{categories.size>0 && <select aria-label="规则分类" value={category} onChange={byCategory}>
        <option value="">全部分类</option>{Array.from(categories).map(/** 显示当前批次真实分类。参数为分类字符串，返回选项，无异常。 */
          name=><option key={name} value={name}>{name}</option>)}</select>}
      <select className="rv-batches" aria-label="处理结果" onChange={change} value={filter}>
        <option value="">全部结果</option>{Object.entries(actions).map(/** 显示操作名称。参数为键值对，返回选项，无异常。 */
          ([key,name])=><option key={key} value={key}>{name}</option>)}
      </select></div>
    </div>
    {rows.length ? <div className="table-wrap"><table>
      <thead><tr><th>消息来源</th><th>会话 / 发送者</th><th>脱敏内容</th><th>处理</th><th>判定依据</th>{admin && <th>受限区</th>}</tr></thead>
      <tbody>{rows.slice(offset,offset+limit).map(/** 生成逐条明细。参数是行及页内序号，返回表格行，无异常。 */
        (row,index)=><tr key={row.id}>
          <td>{row.shard} · {row.source_id}<br/><small>{new Date(row.timestamp*1000).toLocaleString("zh-CN")}</small></td>
          <td>{row.conversation}<br/><small>{row.sender}</small></td><td className="wrap rv-text">{row.text || "—"}</td>
          <td><span className={"badge "+tones[row.action]}>{actions[row.action]}</span></td>
          <td className="wrap">{row.category && <div><strong>{row.level ? "第 "+row.level+" 级 · " : ""}{row.category}</strong></div>}{row.reason}<br/><small>{row.flags.join(" · ")}</small></td>
          {admin && <td><button className="link" value={index+offset} onClick={raw}>原文对照</button></td>}
        </tr>)}</tbody>
    </table></div> : <p className="empty">没有符合条件的消息</p>}
    <Pages limit={limit} total={rows.length} offset={offset} move={setOffset}/>
    {admin && original && <RawMessage id={original.raw_id} close={close} cleaned={original.text}/>}
  </>
}
