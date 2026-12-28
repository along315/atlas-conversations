import { useEffect, useState, type MouseEvent } from "react"
import { BookOpenCheck, ChevronRight, Database, Download, FileInput, Layers3, LogOut, Menu, MessagesSquare, PanelsTopLeft, Store } from "lucide-react"
import { logout, type User } from "./api"
import { useMenu } from "./ReviewUI"
import ReviewDesk from "./ReviewDesk"
import ImportDesk from "./ImportDesk"
import { Knowledge, Exports } from "./Distribution"
import IndexDesk from "./IndexDesk"
import "./atlas.css"
import "./product.css"

const pages = [
  {label:"审核工作台", icon:PanelsTopLeft},
  {label:"导入清洗", icon:FileInput},
  {label:"知识检索", icon:BookOpenCheck},
  {label:"数据导出", icon:Download},
  {label:"索引维护", icon:Database},
]
const roles: Record<string,string> = {admin:"管理员", operator:"运营人员", reviewer:"审核员", service:"服务账号", visitor:"访客", agent:"坐席"}

/** 组织店铺级工作台。参数 user 为已验证的 User，返回带导航与分权页面的 React 节点，无外抛异常。 */
export default function Product({user}: {user:User}) {
  const manage = ["admin","operator","reviewer"].includes(user.role)
  const read = manage || user.role==="agent"
  const review = ["admin","reviewer"].includes(user.role)
  const [page,setPage] = useState(manage ? 0 : 2)
  const [target,setTarget] = useState("")
  const [dirty,setDirty] = useState(false)
  const [busy,setBusy] = useState(false)
  const menu = useMenu()
  /** 防止浏览器关闭导致编辑丢失。无参数，返回移除监听的函数，无异常。 */
  useEffect(() => {
    if (!dirty && !busy) return
    /** 请求浏览器确认。参数 event 为页面关闭事件，无返回值、无异常。 */
    function guard(event:BeforeUnloadEvent) { event.preventDefault() }
    window.addEventListener("beforeunload",guard)
    /** 解除关闭保护。无参数、返回值及异常。 */
    return () => window.removeEventListener("beforeunload",guard)
  },[dirty,busy])
  /** 校验进行中的编辑。无参数，返回能否离开当前资源的布尔值，不抛异常。 */
  function leave() {
    if (busy || (dirty && !window.confirm("放弃未保存的修改？"))) return false
    setDirty(false)
    return true
  }
  /** 打开指定功能。参数 next 为数字页码、id 为可选会话标识，返回空，无异常。 */
  function go(next:number, id="") {
    menu.close()
    if (page === next && !id) return
    if (!leave()) return
    setTarget(id)
    setPage(next)
    window.scrollTo(0,0)
  }
  /** 响应侧栏按钮。参数 event 为点击事件，无返回值及异常。 */
  function navigate(event:MouseEvent<HTMLButtonElement>) { go(Number(event.currentTarget.value)) }
  /** 打开清洗页。无参数、返回值及异常。 */
  function imports() { go(1) }
  /** 根据会话编号定位审核项。参数 id 为可选字符串，无返回值及异常。 */
  function inspect(id="") { go(0,id) }
  /** 安全退出。无参数及返回值，失败由共享登录入口处理。 */
  function signOut() { if (leave()) void logout() }

  return <div className={menu.open ? "app nav-open" : "app"} data-product="conversations">
    <aside className="sidebar" id="nav">
      <div className="brand"><span className="brand-mark"><Layers3/></span>Atlas</div>
      <div className="product"><MessagesSquare/><strong>对话数据工坊</strong></div>
      <nav className="nav" aria-label="工作空间">
        {read && pages.map(/** 按权限生成菜单。参数为页面描述与数字下标，返回菜单或空节点，无异常。 */
          ({label,icon:Icon},index) => {
            if (((index < 2 || index === 4) && !manage) || (index === 3 && !review)) return null
            return <div key={label}>{(index===0 || index===2) && <div className="nav-label">{index===0?"数据治理":"知识分发"}</div>}
              <button className="nav-item" aria-current={page===index?"page":undefined} value={index} disabled={busy} onClick={navigate}><Icon/>{label}</button></div>
          })}
      </nav>
      <div className="sidebar-footer"><span className="avatar">{user.name.slice(0,1)}</span>
        <div>{user.name}<small>{roles[user.role] ?? user.role}</small></div>
        <button className="icon-btn" disabled={busy} aria-label="退出登录" title="退出登录" onClick={signOut}><LogOut/></button>
      </div>
    </aside>
    {menu.open && <button className="backdrop" aria-label="收起导航" onClick={menu.close}/>}
    <div className="workspace" inert={menu.open}>
      <header className="topbar">
        <button className="icon-btn menu-toggle" aria-controls="nav" aria-label="菜单" aria-expanded={menu.open} onClick={menu.toggle} ref={menu.button}><Menu/></button>
        <div className="breadcrumb"><span>对话数据工坊</span><ChevronRight/><strong>{read?pages[page].label:"访问受限"}</strong></div>
        <div className="top-actions"><Store size={16}/>{({"shop-a":"A 店","shop-b":"B 店"} as Record<string,string>)[user.shop_id] ?? user.shop_id}</div>
      </header>
      <main className="content">
        {page === 0 && <ReviewDesk user={user} initial={target} review={review} imports={imports} leave={leave} dirty={setDirty} busy={busy} lock={setBusy}/>}
        {page === 1 && <ImportDesk admin={user.role==="admin"} inspect={inspect} lock={setBusy} busy={busy}/>}
        {page === 2 && (read?<Knowledge inspect={manage ? inspect : undefined}/>:<section className="panel stack"><h1>访问受限</h1><p>当前角色无权读取本店知识或对话。</p><button onClick={signOut}>切换账号</button></section>)}
        {page === 3 && <Exports inspect={manage ? inspect : undefined} busy={busy} lock={setBusy}/>}
        {page === 4 && manage && <IndexDesk review={review} inspect={inspect} busy={busy} lock={setBusy}/>}
      </main>
    </div>
  </div>
}
