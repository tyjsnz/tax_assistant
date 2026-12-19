"""生成小红书内容卡片（1080×1440 PNG）。运行：.venv/bin/python marketing/xiaohongshu/build_cards.py"""
from __future__ import annotations

import asyncio
from pathlib import Path

from playwright.async_api import async_playwright

OUT = Path(__file__).resolve().parent
CHROME = (
    "/Users/shanengzhi/Library/Caches/ms-playwright/chromium-1248/chrome-mac-arm64/"
    "Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
)

BASE = r'''
*{box-sizing:border-box;margin:0;padding:0}
html,body{width:1080px;height:1440px;overflow:hidden;background:#080d16;color:#f2f6fc;
  font-family:"PingFang SC","Hiragino Sans GB","Microsoft YaHei",-apple-system,sans-serif}
.card{position:relative;width:1080px;height:1440px;overflow:hidden;background:
  radial-gradient(900px 700px at 92% -8%, rgba(63,240,184,.16), transparent 62%),
  radial-gradient(820px 720px at -10% 108%, rgba(91,157,255,.18), transparent 66%),
  linear-gradient(155deg,#0a111d 0%,#080d16 58%,#0b121e 100%);
  padding:64px 70px 56px;display:flex;flex-direction:column;isolation:isolate}
.card:before{content:"";position:absolute;inset:0;pointer-events:none;opacity:.22;z-index:-1;
  background-image:radial-gradient(rgba(255,255,255,.45) 1px,transparent 1.3px);background-size:34px 34px;
  mask-image:linear-gradient(180deg,rgba(0,0,0,.7),transparent 70%)}
.card:after{content:"";position:absolute;width:520px;height:520px;border-radius:50%;right:-240px;top:-230px;
  background:linear-gradient(135deg,rgba(63,240,184,.22),rgba(91,157,255,.04));filter:blur(6px);z-index:-1}
.brand{display:flex;align-items:center;gap:14px;font-size:22px;color:#aebbd0;letter-spacing:.4px}
.logo{width:44px;height:44px;border-radius:13px;background:linear-gradient(135deg,#3ff0b8,#5b9dff);
  color:#04131a;display:grid;place-items:center;font-size:24px;font-weight:900;box-shadow:0 8px 28px rgba(63,240,184,.22)}
.brand b{color:#f2f6fc;font-weight:700}
.page{margin-left:auto;font-size:20px;letter-spacing:2px;color:#8190a6;font-variant-numeric:tabular-nums}
.kicker{display:inline-flex;align-items:center;gap:12px;align-self:flex-start;margin-top:58px;padding:10px 20px;
  border:1px solid rgba(255,255,255,.12);border-radius:999px;background:rgba(255,255,255,.04);
  font-size:24px;color:#c8d4e4;letter-spacing:.5px}
.kicker i{display:block;width:9px;height:9px;border-radius:50%;background:#3ff0b8;box-shadow:0 0 14px #3ff0b8}
h1{margin-top:34px;font-size:100px;line-height:1.22;font-weight:900;letter-spacing:-2.5px}
h1 .grad{background:linear-gradient(115deg,#3ff0b8 5%,#7aa9ff 62%,#b99cff);-webkit-background-clip:text;background-clip:text;color:transparent}
h1 .light{color:#f7f3e8}
.sub{margin-top:32px;font-size:35px;line-height:1.55;color:#b7c3d4;max-width:850px}
.footer{margin-top:auto;display:flex;align-items:center;gap:14px;color:#7f8da3;font-size:21px;padding-top:28px;border-top:1px solid rgba(255,255,255,.09)}
.footer b{color:#c6d2e2;font-weight:600}
.footer .site{margin-left:auto;color:#8ea0b9;font-variant-numeric:tabular-nums}
.hl{color:#3ff0b8}
.amber{color:#ffd166}
.blue{color:#8ab4ff}
.pink{color:#ff9fb8}
.pill{display:inline-flex;align-items:center;padding:8px 16px;border-radius:10px;font-size:24px;font-weight:700;background:rgba(63,240,184,.12);color:#3ff0b8;border:1px solid rgba(63,240,184,.22)}
.pill.amber{background:rgba(255,209,102,.11);color:#ffd166;border-color:rgba(255,209,102,.22)}
.pill.blue{background:rgba(138,180,255,.12);color:#8ab4ff;border-color:rgba(138,180,255,.22)}
.pill.pink{background:rgba(255,159,184,.12);color:#ff9fb8;border-color:rgba(255,159,184,.22)}
'''


def shell(body: str, page: int, *, dark_footer: str = "税小智 · 给小老板的本地财税工具") -> str:
    return f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><style>{BASE}</style></head>
<body><div class="card">
  <div class="brand"><div class="logo">税</div><div><b>税小智</b> · 给小老板的财税工具</div><div class="page">0{page} / 06</div></div>
  {body}
  <div class="footer"><b>{dark_footer}</b><span class="site">tax.flacn.net</span></div>
</div></body></html>'''


CARDS: list[tuple[str, str]] = []

CARDS.append(("01_cover", shell('''
  <div class="kicker"><i></i>一个人管一家小公司，真实感受</div>
  <h1><span class="light">开公司以后</span><br>我最怕的不是报税<br><span class="grad">是账和税<br>一直算不清。</span></h1>
  <div class="sub">开票前不知道要交多少税，月底不知道钱花哪了，注销时不知道从哪开始……<br>所以，我把这些事做成了一个本地小工具。</div>
  <div style="margin-top:52px;display:grid;grid-template-columns:repeat(4,1fr);gap:14px">
    <div style="padding:22px 16px;border-radius:18px;background:rgba(255,255,255,.05);border:1px solid rgba(255,255,255,.1);text-align:center"><div style="font-size:34px">🧾</div><div style="font-size:25px;font-weight:700;margin-top:8px">开票算税</div></div>
    <div style="padding:22px 16px;border-radius:18px;background:rgba(255,255,255,.05);border:1px solid rgba(255,255,255,.1);text-align:center"><div style="font-size:34px">📥</div><div style="font-size:25px;font-weight:700;margin-top:8px">发票入账</div></div>
    <div style="padding:22px 16px;border-radius:18px;background:rgba(255,255,255,.05);border:1px solid rgba(255,255,255,.1);text-align:center"><div style="font-size:34px">📊</div><div style="font-size:25px;font-weight:700;margin-top:8px">经营分析</div></div>
    <div style="padding:22px 16px;border-radius:18px;background:rgba(255,255,255,.05);border:1px solid rgba(255,255,255,.1);text-align:center"><div style="font-size:34px">🧯</div><div style="font-size:25px;font-weight:700;margin-top:8px">注销向导</div></div>
  </div>
  <div style="margin-top:24px;font-size:26px;color:#98a7bc">开票、记账、报税、经营、注销，尽量放进一个工具里。</div>
''', 1)))

CARDS.append(("02_pain", shell('''
  <div class="kicker"><i></i>这些瞬间，你是不是也经历过？</div>
  <h1 style="font-size:86px;margin-top:28px"><span class="light">小老板的<br>四个“算不清”</span></h1>
  <div style="margin-top:42px;display:flex;flex-direction:column;gap:20px">
    <div style="padding:26px 28px;border-radius:24px;background:rgba(255,255,255,.045);border:1px solid rgba(255,255,255,.1);display:flex;gap:22px;align-items:center">
      <div style="width:64px;height:64px;border-radius:18px;background:rgba(63,240,184,.12);display:grid;place-items:center;font-size:30px">🧾</div>
      <div><div style="font-size:34px;font-weight:800">开票前：这 9 万要交多少税？</div><div style="font-size:24px;color:#93a2b7;margin-top:6px">专票、普票、免税额度、附加税……越查越乱</div></div>
    </div>
    <div style="padding:26px 28px;border-radius:24px;background:rgba(255,255,255,.045);border:1px solid rgba(255,255,255,.1);display:flex;gap:22px;align-items:center">
      <div style="width:64px;height:64px;border-radius:18px;background:rgba(255,209,102,.12);display:grid;place-items:center;font-size:30px">📊</div>
      <div><div style="font-size:34px;font-weight:800">月底：钱花哪了？哪个项目赚了？</div><div style="font-size:24px;color:#93a2b7;margin-top:6px">账上有收入，但利润一直是“感觉还行”</div></div>
    </div>
    <div style="padding:26px 28px;border-radius:24px;background:rgba(255,255,255,.045);border:1px solid rgba(255,255,255,.1);display:flex;gap:22px;align-items:center">
      <div style="width:64px;height:64px;border-radius:18px;background:rgba(138,180,255,.12);display:grid;place-items:center;font-size:30px">🔁</div>
      <div><div style="font-size:34px;font-weight:800">报税前：发票、流水、台账对不上</div><div style="font-size:24px;color:#93a2b7;margin-top:6px">赊销记成收款，收了钱又忘了冲应收</div></div>
    </div>
    <div style="padding:26px 28px;border-radius:24px;background:rgba(255,255,255,.045);border:1px solid rgba(255,255,255,.1);display:flex;gap:22px;align-items:center">
      <div style="width:64px;height:64px;border-radius:18px;background:rgba(255,159,184,.12);display:grid;place-items:center;font-size:30px">🧯</div>
      <div><div style="font-size:34px;font-weight:800">注销时：不知道还要清哪些事</div><div style="font-size:24px;color:#93a2b7;margin-top:6px">税务、工商、社保、银行、印章，顺序全乱</div></div>
    </div>
  </div>
  <div class="sub" style="margin-top:32px;font-size:30px">不是不认真，是事情太碎。<span class="hl">一个人，真的很容易乱。</span></div>
''', 2)))

CARDS.append(("03_invoice_tax", shell('''
  <div class="kicker"><i></i>开票之前，先把税算明白</div>
  <h1 style="font-size:84px;margin-top:28px"><span class="light">开 9 万专票，<br>到底要交多少税？</span></h1>
  <div style="margin-top:36px;background:#f7f3e8;color:#13202d;border-radius:26px;padding:34px 38px;box-shadow:0 24px 60px rgba(0,0,0,.35);transform:rotate(-1deg)">
    <div style="display:flex;justify-content:space-between;align-items:center;border-bottom:1px dashed #c9c2b1;padding-bottom:18px;margin-bottom:18px">
      <div style="font-size:25px;font-weight:800;letter-spacing:2px">开票算税 · 估算单</div><div style="font-size:22px;color:#6d746f">小规模 · 1% 征收率</div>
    </div>
    <div style="display:flex;justify-content:space-between;font-size:30px;padding:10px 0"><span>价税合计</span><b>¥90,000.00</b></div>
    <div style="display:flex;justify-content:space-between;font-size:30px;padding:10px 0"><span>不含税销售额</span><b>¥89,108.91</b></div>
    <div style="display:flex;justify-content:space-between;font-size:30px;padding:10px 0"><span>增值税</span><b>¥891.09</b></div>
    <div style="display:flex;justify-content:space-between;font-size:30px;padding:10px 0"><span>附加税费</span><b>¥53.47</b></div>
    <div style="display:flex;justify-content:space-between;align-items:baseline;border-top:2px solid #13202d;margin-top:14px;padding-top:20px"><span style="font-size:34px;font-weight:800">税额合计</span><b style="font-size:62px;letter-spacing:-1px">¥944.56</b></div>
  </div>
  <div style="margin-top:26px;font-size:24px;color:#96a5b8;line-height:1.6">* 假设本期无其他开票、季度额度内、城建税按 7% 估算，附加税减半；<br>实际以当地电子税务局申报为准。</div>
  <div style="margin-top:28px;font-size:34px;font-weight:700"><span class="hl">先算再开，报价不心虚。</span>专票/普票、按季/按月都能算。</div>
''', 3)))

CARDS.append(("04_invoice_flow", shell('''
  <div class="kicker"><i></i>发票，不该再手工抄一遍</div>
  <h1 style="font-size:88px;margin-top:28px"><span class="light">PDF 丢进去，<br>剩下的交给系统。</span></h1>
  <div style="margin-top:44px;display:flex;flex-direction:column;gap:0">
    <div style="display:flex;gap:24px;align-items:stretch">
      <div style="width:74px;display:flex;flex-direction:column;align-items:center"><div style="width:46px;height:46px;border-radius:50%;background:#3ff0b8;color:#04131a;display:grid;place-items:center;font-size:25px;font-weight:900">1</div><div style="flex:1;width:2px;background:linear-gradient(#3ff0b8,rgba(63,240,184,.12))"></div></div>
      <div style="flex:1;padding-bottom:28px"><div style="font-size:38px;font-weight:800">识别电子税务局 PDF 发票</div><div style="font-size:26px;color:#98a7bc;margin-top:6px">号码、日期、购销方、不含税金额、税额、价税合计</div></div>
    </div>
    <div style="display:flex;gap:24px;align-items:stretch">
      <div style="width:74px;display:flex;flex-direction:column;align-items:center"><div style="width:46px;height:46px;border-radius:50%;background:#7aa9ff;color:#04131a;display:grid;place-items:center;font-size:25px;font-weight:900">2</div><div style="flex:1;width:2px;background:linear-gradient(#7aa9ff,rgba(122,169,255,.12))"></div></div>
      <div style="flex:1;padding-bottom:28px"><div style="font-size:38px;font-weight:800">匹配银行流水，或直接入账</div><div style="font-size:26px;color:#98a7bc;margin-top:6px">已收款记银行存款；赊销记应收账款，不再糊里糊涂</div></div>
    </div>
    <div style="display:flex;gap:24px;align-items:stretch">
      <div style="width:74px;display:flex;flex-direction:column;align-items:center"><div style="width:46px;height:46px;border-radius:50%;background:#ffd166;color:#1d1604;display:grid;place-items:center;font-size:25px;font-weight:900">3</div><div style="flex:1;width:2px;background:linear-gradient(#ffd166,rgba(255,209,102,.12))"></div></div>
      <div style="flex:1;padding-bottom:28px"><div style="font-size:38px;font-weight:800">应收应付，有始有终</div><div style="font-size:26px;color:#98a7bc;margin-top:6px">收款/付款登记 → 自动生成凭证，冲减应收/应付</div></div>
    </div>
    <div style="display:flex;gap:24px;align-items:stretch">
      <div style="width:74px;display:flex;flex-direction:column;align-items:center"><div style="width:46px;height:46px;border-radius:50%;background:#b99cff;color:#171027;display:grid;place-items:center;font-size:25px;font-weight:900">4</div></div>
      <div style="flex:1"><div style="font-size:38px;font-weight:800">生成台账和凭证</div><div style="font-size:26px;color:#98a7bc;margin-top:6px">同一张发票全流程可追溯，不用重复录</div></div>
    </div>
  </div>
  <div style="margin-top:26px;padding:24px 28px;border-radius:20px;background:rgba(63,240,184,.07);border:1px solid rgba(63,240,184,.18);font-size:29px;line-height:1.55"><span class="hl">重点：</span>已入账记录禁止直接删除；不自动申报；每一步都有确认。</div>
''', 4)))

CARDS.append(("05_business", shell('''
  <div class="kicker"><i></i>报税之外，老板更该看这个</div>
  <h1 style="font-size:88px;margin-top:28px"><span class="light">哪个项目赚钱？<br><span class="grad">以前靠感觉，<br>现在看项目利润。</span></span></h1>
  <div style="margin-top:32px;display:grid;grid-template-columns:1fr 1fr 1fr;gap:18px">
    <div style="padding:26px 24px;border-radius:22px;background:rgba(255,255,255,.05);border:1px solid rgba(255,255,255,.11)"><div style="font-size:24px;color:#98a7bc">项目收入（不含税）</div><div style="font-size:46px;font-weight:900;margin-top:10px">¥10,000</div></div>
    <div style="padding:26px 24px;border-radius:22px;background:rgba(255,255,255,.05);border:1px solid rgba(255,255,255,.11)"><div style="font-size:24px;color:#98a7bc">直接费用</div><div style="font-size:46px;font-weight:900;margin-top:10px">¥3,000</div></div>
    <div style="padding:26px 24px;border-radius:22px;background:rgba(63,240,184,.1);border:1px solid rgba(63,240,184,.24)"><div style="font-size:24px;color:#9ee8cd">项目利润</div><div style="font-size:46px;font-weight:900;margin-top:10px;color:#3ff0b8">¥7,000</div></div>
  </div>
  <div style="margin-top:34px;display:flex;flex-direction:column;gap:18px">
    <div style="font-size:34px;line-height:1.5"><span class="hl">📊 项目利润</span>：项目收入 − 同项目直接费用</div>
    <div style="font-size:34px;line-height:1.5"><span class="blue">👥 客户收入</span>：哪个客户贡献最多，一眼看到</div>
    <div style="font-size:34px;line-height:1.5"><span class="amber">💵 现金流</span>：收了多少钱、付了多少钱</div>
    <div style="font-size:34px;line-height:1.5"><span class="pink">🤝 应收应付</span>：还有多少钱没收/没付</div>
  </div>
  <div style="margin-top:30px;font-size:29px;color:#a8b5c6;line-height:1.55">同一套台账，加一个“项目标签”就够了。<br><span style="color:#f2f6fc;font-weight:700">不是第二套账；是老板看得懂的管理口径。</span></div>
''', 5)))

CARDS.append(("06_end", shell('''
  <div class="kicker"><i></i>给小规模纳税人的本地财税搭子</div>
  <h1 style="font-size:116px;margin-top:32px;letter-spacing:-2px"><span class="grad">税小智</span></h1>
  <div style="margin-top:14px;font-size:41px;font-weight:700;line-height:1.5">一个人，也能把<br>账和税理清楚。</div>
  <div style="margin-top:38px;display:grid;grid-template-columns:1fr 1fr;gap:16px">
    <div style="padding:22px 24px;border-radius:18px;background:rgba(255,255,255,.05);border:1px solid rgba(255,255,255,.1);font-size:29px"><span class="hl">🧾</span> 开票算税</div>
    <div style="padding:22px 24px;border-radius:18px;background:rgba(255,255,255,.05);border:1px solid rgba(255,255,255,.1);font-size:29px"><span class="blue">📥</span> 发票解析与入账</div>
    <div style="padding:22px 24px;border-radius:18px;background:rgba(255,255,255,.05);border:1px solid rgba(255,255,255,.1);font-size:29px"><span class="amber">📊</span> 经营分析</div>
    <div style="padding:22px 24px;border-radius:18px;background:rgba(255,255,255,.05);border:1px solid rgba(255,255,255,.1);font-size:29px"><span class="pink">🧾</span> 公司注销向导</div>
  </div>
  <div style="margin-top:34px;padding:26px 28px;border-radius:20px;background:rgba(63,240,184,.08);border:1px solid rgba(63,240,184,.2);font-size:30px;line-height:1.55">
    <b style="color:#3ff0b8">本地运行</b> · 数据在自己电脑<br>
    <b style="color:#3ff0b8">不自动申报</b> · 税额由规则计算，不靠 AI 猜<br>
    <b style="color:#3ff0b8">只做草稿和辅助</b> · 不替代会计与电子税务局
  </div>
  <div style="margin-top:32px;display:flex;align-items:center;gap:14px;font-size:33px;font-weight:700">官网：<span style="color:#3ff0b8;letter-spacing:.5px">tax.flacn.net</span></div>
  <div style="margin-top:10px;font-size:24px;color:#8e9eb4">macOS / Windows 桌面版 · 在线演示</div>
  <div style="margin-top:44px;padding-top:26px;border-top:1px solid rgba(255,255,255,.09);font-size:30px;line-height:1.5;color:#c9d5e3">如果你也是一个人管一家小公司，<br><span style="color:#f2f6fc;font-weight:800">希望这个工具能让你少一点“算不清”。</span></div>
''', 6, dark_footer="税小智 · 工具只做辅助，不替代专业判断")))


async def main() -> None:
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, executable_path=CHROME, args=["--no-sandbox"])
        page = await browser.new_page(viewport={"width": 1080, "height": 1440}, device_scale_factor=1)
        for name, html in CARDS:
            await page.set_content(html, wait_until="load")
            await page.wait_for_timeout(300)
            await page.screenshot(path=str(OUT / f"{name}.png"), full_page=False)
            print("wrote", OUT / f"{name}.png")
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
