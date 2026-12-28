import { useEffect, useRef, useState, type FormEvent, type MouseEvent } from "react"
import { BookOpen, CheckCircle2, Download, FileCheck2, RefreshCw, Search } from "lucide-react"
import { api } from "./api"
import { dateText, failure, Pages, params, useQuery, Waiting } from "./ReviewUI"

type Article = {
  id:string; article_id:string; chunk_id:string; version:number; product_id:string; question:string; scene:string
  confidence:number; source:string; source_version:string; reviewer:string; published_at:string; score:number
  recommended_reply:string; origin?:string; extraction_id?:string|null; chunk_text:string; model:string; metric:string; dimension:number
}
type Manifest = {id:string; format:string; count:number; at:string; affected:number; digest:string; samples:{row:number; id:string; version:number; source:string; article_id:string; chunk_id:string; active:boolean}[]}
type Trace = {inspect?:(id:string)=>void}
const formats:Record<string,string> = {sharegpt:"ShareGPT · 多轮对话",alpaca:"Alpaca · 指令样本",openai:"OpenAI · JSONL",rag:"RAG · CSV",dpo:"DPO · 偏好对",exam:"考核素材 · JSON"}

/** 检索已审核知识并展示召回依据。参数 inspect 为可选的会话跳转函数，返回知识工作区，请求异常可重试。 */
export function Knowledge({inspect}:Trace) {
  const [filters,setFilters] = useState<Record<string,string>>({})
  const [offset,setOffset] = useState(0)
  const [epoch,setEpoch] = useState(0)
  const limit = 10
  const result = useQuery<{items:Article[];total:number;mode:string}>("/api/knowledge/search?"+params({...filters,limit,offset}),epoch)
  /** 重复查询也回源，避免展示已撤回版本。参数 event 为搜索表单事件，无返回值及异常。 */
  function submit(event:FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setFilters(Object.fromEntries(new FormData(event.currentTarget)) as Record<string,string>)
    setOffset(0)
    setEpoch(epoch+1)
  }
  /** 回到来源。参数 event 为点击事件，无返回值及异常。 */
  function trace(event:MouseEvent<HTMLButtonElement>) {inspect?.(event.currentTarget.value)}
  return <>
    <div className="page-head"><div><h1>知识检索</h1><p>检索当前生效的问答，核对命中片段、置信度与审核版本。</p></div>
      {result.data && <span className="badge info">{result.data.mode==="local"?"本地索引":result.data.mode}</span>}</div>
    <form className="panel toolbar" onSubmit={submit}>
      <label className="field">关键词<input name="q" type="search" maxLength={1000} placeholder="搜索已发布知识"/></label>
      <label className="field">商品编码<input name="product_id" maxLength={80} placeholder="全部商品"/></label>
      <label className="field">场景<input name="scene" maxLength={64} placeholder="全部场景"/></label>
      <label className="field">最低置信度<input name="min_confidence" type="number" min="0" max="1" step="0.01" placeholder="0 至 1"/></label>
      <button className="primary"><Search/>检索</button>
    </form>
    {!result.data ? <Waiting {...result}/> : <>
      <div className="between"><h2>已发布知识 · {result.data.total}</h2><small>按相关度与发布时间排序</small></div>
      {result.data.items.map(/** 显示单个已发布版本。参数为命中文章，返回文章节点，无异常。 */
        article=><article key={article.id} className="panel stack">
          <div className="panel-head"><h2><BookOpen/>{article.question}</h2><span className="badge success">v{article.version} · {article.scene}</span></div>
          <p className="rv-text">{article.recommended_reply}</p>
          <div className="actions">
            <span className="tag">{article.product_id}</span>
            {article.origin && <span className="tag">{article.origin==="llm_reviewed"?"模型提炼 · 人工复核":"人工发布"}</span>}<span className="tag">置信度 {(article.confidence*100).toFixed(0)}%</span>
            {filters.q?.trim() && <span className="tag">相关度 {article.score.toFixed(3)}</span>}
            <small>{article.source} · {article.reviewer} · {dateText(article.published_at)}</small>
          </div>
          <div className="between"><details><summary>索引与来源</summary>
            <dl className="kv"><dt>知识编号</dt><dd>{article.id}</dd><dt>文章编号</dt><dd>{article.article_id}</dd>
              {article.extraction_id && <><dt>提炼编号</dt><dd className="mono">{article.extraction_id}</dd></>}
              <dt>来源版本</dt><dd>{article.source_version}</dd><dt>命中片段</dt><dd>{article.chunk_text}</dd>
              <dt>片段编号</dt><dd>{article.chunk_id}</dd><dt>向量空间</dt><dd>{article.model} · {article.dimension} 维 · {article.metric}</dd>
            </dl>
          </details>
          {inspect && <button className="link" value={article.id} onClick={trace}>回查会话</button>}</div>
        </article>)}
      {!result.data.total && <div className="panel empty">没有命中已发布问答，请调整检索条件。</div>}
      <Pages offset={offset} limit={limit} total={result.data.total} move={setOffset}/>
    </>}
  </>
}

/** 请求下载并回读历史清单。参数为可选会话跳转、写入状态和锁函数，返回分发页。网络错误就地恢复。 */
export function Exports({inspect,busy,lock}:Trace & {busy:boolean;lock:(value:boolean)=>void}) {
  const [error,setError] = useState("")
  const [notice,setNotice] = useState("")
  const [offset,setOffset] = useState(0)
  const [epoch,setEpoch] = useState(0)
  const limit = 8
  const delivery = useRef<AbortController|null>(null)
  /** 账号切换、退出或卸载后立即终止文件交付。无参数，返回清理函数，无异常。 */
  useEffect(() => {
    /** 禁止旧身份的迟到文件触发浏览器下载。无参数、返回值或异常。 */
    return () => delivery.current?.abort()
  },[])
  const result = useQuery<{items:Manifest[]}>("/api/exports?"+params({limit,offset}),epoch)
  /** 手动刷新撤回影响。无参数、返回值及异常。 */
  function reload() {setEpoch(epoch+1)}
  /** 切换历史页。参数 event 是带偏移量按钮事件，无返回值及异常。 */
  function change(event:MouseEvent<HTMLButtonElement>) {setOffset(Number(event.currentTarget.value))}
  /** 生成真实二进制产物。参数 event 为导出表单事件，返回空任务。非下载响应视作错误，拒绝保存。 */
  async function submit(event:FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy || delivery.current) return
    const controller = new AbortController()
    delivery.current = controller
    const form = new FormData(event.currentTarget)
    const format = String(form.get("format"))
    const product_id = String(form.get("product_id"))
    setError("")
    setNotice("")
    lock(true)
    try {
      // 公共 JSON 客户端会解析内容，导出需保留 CSV、JSONL 原始字节与响应头中的凭证。
      const response = await fetch("/api/exports/"+format+"?"+params({product_id}),{mode:"same-origin",credentials:"same-origin",cache:"no-store",redirect:"error",signal:controller.signal})
      if (response.status===401) await api("/api/auth/me")
      if (!response.ok) {
        const detail = response.headers.get("content-type")?.includes("json") ? (await response.json()).detail : ""
        throw new Error(typeof detail==="string" && detail ? detail : "导出失败，请核对范围与权限。")
      }
      const id = response.headers.get("X-Export-Id")
      if (!id || !response.headers.get("Content-Disposition")?.includes("attachment")) throw new Error("未收到有效的下载凭证。")
      const content = await response.blob()
      if (controller.signal.aborted) return
      const link = document.createElement("a")
      link.href = URL.createObjectURL(content)
      link.download = format+"-"+id+(format==="openai"?".jsonl":format==="rag"?".csv":".json")
      link.click()
      /** 延迟释放下载引用。无参数、返回值及异常。 */
      window.setTimeout(()=>URL.revokeObjectURL(link.href),30000)
      setNotice("已生成 "+link.download+" · 跳过 "+(response.headers.get("X-Export-Skipped")??"—")+" 条")
      setOffset(0)
      reload()
    } catch(cause) {setError(failure(cause))}
    finally {delivery.current = null; lock(false)}
  }
  return <>
    <div className="page-head"><div><h1>数据导出</h1><p>从生效版本生成文件，DPO 仅收录已标注偏好对。</p></div></div>
    <form onSubmit={submit} className="panel toolbar">
      <label className="field">文件格式<select name="format">{Object.entries(formats).map(/** 构建格式选项。参数为键值对，返回选项，无异常。 */
        ([key,title])=><option key={key} value={key}>{title}</option>)}</select></label>
      <label className="field">商品编码<input name="product_id" placeholder="全部商品"/></label>
      <button className="primary" disabled={busy}><Download/>{busy?"生成中…":"生成并下载"}</button>
    </form>
    {notice && <div role="status" className="notice success"><CheckCircle2 size={17}/>{notice}</div>}
    {error && <div role="alert" className="notice danger">{error}</div>}
    <section className="panel stack">
      <div className="panel-head"><h2><FileCheck2/>历史清单</h2><button className="small" onClick={reload}><RefreshCw/>刷新影响</button></div>
      {!result.data ? <Waiting {...result}/> : <>
        {result.data.items.map(/** 按清单分组。参数为导出凭证，返回折叠面板，无异常。 */
          batch=><ManifestRows key={batch.id} batch={batch} inspect={inspect}/>)}
        {!result.data.items.length && <div className="empty">本页暂无导出记录</div>}
        {(offset>0 || result.data.items.length===limit) && <div className="pagination"><button disabled={!offset || busy} value={offset-limit} onClick={change}>上一页</button>
          <span>第 {offset/limit+1} 页</span><button disabled={result.data.items.length<limit || busy} value={offset+limit} onClick={change}>下一页</button></div>}
      </>}
    </section>
  </>
}

/** 分页创建清单行。参数为清单与可选跳转方法，返回历史样本节点，无外抛异常。 */
function ManifestRows({batch,inspect}:Trace & {batch:Manifest}) {
  const [offset,setOffset] = useState(0)
  const [affected,setAffected] = useState(false)
  const items = affected ? batch.samples.filter(/** 区分失效样本。参数为样本，返回布尔值，无异常。 */
    sample=>!sample.active) : batch.samples
  /** 切换影响范围。无参数、返回值及异常。 */
  function toggle() {setAffected(!affected);setOffset(0)}
  /** 追查最新版本。参数 event 为点击事件，无返回值及异常。 */
  function trace(event:MouseEvent<HTMLButtonElement>) {inspect?.(event.currentTarget.value)}
  return <details className="inset">
    <summary>{formats[batch.format]}　{dateText(batch.at)}　{batch.count} 条　<span className={"badge "+(batch.affected?"warning":"success")}>已失效 {batch.affected}</span></summary>
    <div className="stack"><small>清单 {batch.id}<br/>SHA-256 {batch.digest}</small>
      <label className="check"><input type="checkbox" checked={affected} onChange={toggle}/>仅看失效版本</label>
      {items.slice(offset,offset+20).map(/** 显示样本版本。参数为单行样本，返回记录节点，无异常。 */
        sample=><div key={sample.row}>
          <div className="between">
            <span>#{sample.row}　{sample.source} · v{sample.version}　{sample.active?"生效中":"已失效"}</span>
            {inspect?<button className="link" value={sample.id} onClick={trace}>{sample.id}</button>:<span className="mono">{sample.id}</span>}
          </div>
          <small>文章 {sample.article_id} · 片段 {sample.chunk_id}</small>
        </div>)}
      {!items.length && <small>没有符合条件的样本</small>}
      <Pages offset={offset} limit={20} total={items.length} move={setOffset}/>
    </div>
  </details>
}
