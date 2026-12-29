# article-clipper · 文章入库（图文一起读）

**v1.2 · Windows / macOS · 全程本地跑 · 零第三方依赖 · 不要账号不要钱**

> **第一次用？** 先看 [《先读我-给你的AI.md》](./先读我-给你的AI.md)：把这个文件夹路径丢给你的 AI 助手，让它照着装；以后你只管发文章链接。

你把一篇公众号文章链接丢给 AI，它把文字和**文章里的图**一起读进你的知识库——不是只抄文字。

---

## 它做什么

| 你遇到的 | 它怎么做 |
|---|---|
| 好文章想存进知识库，每次都要自己复制粘贴、还要写话术 | 只发链接，它按固定流程整理成一页笔记存进 `00-Inbox`，回一行「已存」 |
| 文章里都是超声图、流程图、表格，光看文字等于没看 | 正文图全部下载，**逐张看图**，把图里的数字/标注/表格写进笔记，原图一起存档 |
| 文章一多，一条条等很烦 | 一次贴多条链接，它逐条做完给一张总表 |
| 不想装一堆东西 | 只要电脑上有 Python 3，**不用 pip 装任何库** |

## 一条链接发生什么

1. `fetch_article.py` 抓页面：正文文字 + 把 `<img data-src>` 的正文图全下到 `images/`
2. AI 逐张打开 `images/img_01…`，读图里的信息
3. 按模板写成 `<收件箱>/<日期>-<短标题>.md`（一句话 / 要点 / 图里说了什么 / 原文怎么说 / 原文没写）
4. `raw.md` 留底为 `原文.md`；回一行「已存：…」

## 怎么拿到（GitHub）

- 推荐：`git clone https://github.com/Suchengxin1/article-clipper.git`，以后更新在目录里 `git pull` 一次就是最新版
- 或在仓库页点 **Code → Download ZIP** 解压
- **最新版直链**（永远指向 main 最新，不用管版本号）：`https://github.com/Suchengxin1/article-clipper/archive/refs/heads/main.zip`
  （解压出来文件夹叫 `article-clipper-main`，**改回 `article-clipper`**）
- 或者直接把地址发给你的 AI：「这是一个把文章存进知识库的技能包，地址是 https://github.com/Suchengxin1/article-clipper 。你把它下载下来，照着里面的《先读我-给你的AI.md》帮我装到知识库里。」

## 手动跑一下看看

```bash
python scripts/fetch_article.py "https://mp.weixin.qq.com/s/xxxxxxxx" --out "D:/你的知识库/00-Inbox/附件/2026-12-29-示例"
```

输出：`raw.md`（原文文字，图位是 `![图1](images/img_01.png)`）、`images/`、`meta.json`（标题/公众号/日期/图清单）。

## 边界

- 公众号文章：文字 + 正文图，最稳
- 普通网页：能用，但可能混进导航广告
- 小红书：多半要登录，抓不到就复制全文或截图
- **视频号 / 抖音 / B 站**：本包不处理（视频号链接只有口播转写，画面看不到）

## 目录

```
article-clipper/
├─ SKILL.md              给 AI 的完整说明书
├─ 先读我-给你的AI.md    给 AI 的安装说明书
├─ references/笔记模板.md  笔记格式与填写规矩
└─ scripts/fetch_article.py  抓正文+下图（只用标准库）
```
