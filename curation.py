"""Reviewed differences between upstreams. Only listed endpoints can be added."""

import hashlib
import re
from dataclasses import dataclass
from pathlib import PurePosixPath

from upstreams import Candidate


@dataclass(frozen=True)
class Review:
    reason: str
    primary: str = "Kelee"
    supplement: str = "fmz200"
    domains: tuple[str, ...] = ()
    # Restrict a donor pattern to one existing MITM host and a specific path.
    # Each tuple specifies the host, path regex and expected response.
    paths: tuple[tuple[str, str, str], ...] = ()


REVIEWS = {
    "Weibo": Review(
        "保留关注、推荐与分组。只补广告图片和品牌视频域名，跳过图标修改、轻享版和其他应用的规则。",
        domains=("ad.weibo.com", "adimg.vue.weibo.com", "adpinpai.video.weibocdn.com"),
    ),
    "RedPaper": Review(
        "保留小红书信息流与开屏处理，补广告图片、视频分发和上报域名。",
        domains=("ads-img-qc.xhscdn.com", "ads-video-al.xhscdn.com",
                 "ads-video-qc.xhscdn.com", "t-ads.xiaohongshu.com"),
    ),
    "Amap": Review(
        "保留地图和打车页的定向处理，只在已有解密范围内补另一条开屏请求。",
        supplement="ddgksf2013",
        paths=(("m5.amap.com", "/ws/aos/alimama/splash_screen", "empty"),),
    ),
    "BaiduNetDisk": Review(
        "保留网盘活动和开屏处理，单独拦截带版本号的广告交易请求。",
        paths=(("pan.baidu.com", r"/rest/\d\.\d/pcs/adx", "reject"),),
    ),
    "Keep": Review(
        "两个备选来源都覆盖广告预加载。沿用空响应，保留跑步页与训练页面的其余请求。",
        supplement="ddgksf2013",
        paths=(("api.gotokeep.com", r"/ads/v\d/ads/preload", "empty"),),
    ),
    "Taobao": Review(
        "保留原有首页和搜索处理，额外清空本地生活广告接口，不拦截整个淘宝网关。",
        paths=(("acs.m.taobao.com", r"/gw/mtop\.o2o\.ad\.gateway\.get", "json"),),
    ),
    "Chelaile": Review(
        "在车来了客户端的现有域名下补广告目录，保留到站和线路请求。",
        paths=(("api.chelaile.net.cn", "/goocity/advert/", "reject"),),
    ),
    "FC_Box": Review(
        "补丰巢客户端的广告接口，保留取件和微信小程序请求。",
        paths=(("consumer.fcbox.com", r"/v\d/ad/", "reject"),),
    ),
    "QiDian": Review(
        "补起点客户端与书架广告，保留书籍推荐和阅读接口。",
        paths=(("magev6.if.qidian.com", "/argus/api/v1/client/iosad", "reject"),
               ("magev6.if.qidian.com", "/argus/api/v1/bookshelf/getad", "reject")),
    ),
    "Soul": Review(
        "让精确广告域名优先于整站直连，补广告配置接口，保留聊天入口。",
        paths=(("ssp.soulapp.cn", "/api/ad/config", "json"),),
    ),
    "Zhihu": Review(
        "保留回答、评论与首页信息流的处理，只补移动网页版横幅，不重复运行信息流脚本。",
        paths=(("www.zhihu.com", "/commercial_api/banners_v3/mobile_banner", "reject"),),
    ),
    "Weixin_Official_Accounts": Review(
        "保留公众号文章和商品推广处理，补相关阅读中的搜索词，避免屏蔽整个微信图片域名。",
        primary="fmz200", supplement="Kelee",
        paths=(("mp.weixin.qq.com", "/mp/relatedsearchword", "json"),),
    ),
    "KuaiKanComic": Review(
        "快看与快看漫画的广告接口重合。保留客户端页面处理，再覆盖另一条广告路径。",
        paths=(("api.kkmh.com", r"/v\d/advertisement/", "space"),),
    ),
    "MojiWeather": Review(
        "保留天气页面处理，补墨迹开屏和广告素材域名，跳过整站 CDN。",
        domains=("ad.api.moji.com", "adlaunch.moji.com", "ads.mojicdn.com"),
    ),
    "TV_Assistant": Review(
        "乐播投屏保留设备发现与投屏服务，只补两个广告服务域名。",
        domains=("ad.hpplay.cn", "adeng.hpplay.cn"),
    ),
    "QtingFM": Review(
        "在 qtfm.cn 规则之外补蜻蜓旧域名下的广告、开屏和广告素材请求。",
        domains=("ad.qingting.fm", "adlaunch.qingting.fm", "ad-cdn.qingting.fm"),
    ),
    "KuGou": Review(
        "已有酷狗广告服务拦截，补专用素材域名，保留音乐下载域名。",
        domains=("adsfile.bssdlbig.kugou.com",),
    ),
    "QQMusic": Review(
        "保留 QQ 音乐开屏和播放页处理，补 QUIC 广告请求。",
        primary="fmz200", supplement="Kelee", domains=("tmeadquic.y.qq.com",),
    ),
    "SnailSleep": Review(
        "保留睡眠任务页面处理，补蜗牛睡眠独立广告域名。",
        primary="fmz200", supplement="Kelee", domains=("ad.snailsleep.net",),
    ),
    "Kuwo": Review(
        "补酷我专用广告服务，跳过匹配范围更大的关键词规则。",
        domains=("mobilead.kuwo.cn", "ad.kuwo.cn"),
    ),
    "HUPU": Review(
        "保留赛事和社区页面处理，补虎扑广告交易域名，保留承载其他内容的 goblin 接口。",
        domains=("adx.hupu.com", "adx-api.hupu.com"),
    ),
    "AutoHome": Review(
        "补汽车之家广告素材域名，避免按关键词屏蔽整个图片服务。",
        domains=("adm0.autoimg.cn", "adm1.autoimg.cn", "adm2.autoimg.cn", "adm3.autoimg.cn"),
    ),
    "DouBan": Review(
        "保留豆瓣电影和开屏处理，补专用广告图片域名，保留普通图片。",
        domains=("ad.doubanio.com",),
    ),
    "JD": Review("保留京东客户端处理，只补独立广告域名，避免影响商品图片。", domains=("ad.3.cn",)),
    "KuaiShou": Review(
        "补快手商业下载和广告服务，跳过整个第三方下载域名。",
        domains=("cm.downloader.commercial.kuaishou.com", "cm.ad.gifshow.com"),
    ),
    "Himalaya": Review(
        "保留播放与首页响应处理，补喜马拉雅的两处广告服务，避免重叠脚本。",
        domains=("ad.ximalaya.com", "adse-v2.ximalaya.com"),
    ),
    "Snowball": Review("保留雪球启动配置处理，另拦截独立广告服务。", domains=("ad.xueqiu.com",)),
    "XunLei": Review("只补迅雷广告投放域名，保留下载和会员图片服务。", domains=("adsp.xunlei.com",)),
    "YouKu_Video": Review(
        "补优酷移动广告服务，保留播放接口与其他应用共用的域名。",
        domains=("ad.mobile.youku.com", "ad.api.3g.youku.com", "ad.api.mobile.youku.com"),
    ),
    "iQiYi_Video": Review(
        "补爱奇艺移动广告域名，保留主模块对 cupid 的直连和响应处理。",
        domains=("ad.m.iqiyi.com",),
    ),
    "Bilibili": Review("保留可选空降、评论优化和二进制响应处理。避免另一套开屏和播放重写覆盖这些设置。"),
    "Tieba": Review("保留可配置的贴吧协议处理，避免多个脚本重复解码相同的帖子和评论。"),
    "NeteaseCloudMusic": Review("保留可配置的播放与首页处理，避免重复修改同一批加密接口。"),
    "Spotify": Review("保留脚本参数与协议响应处理，避免叠加播放请求脚本。"),
    "Cainiao": Review("保留菜鸟客户端的页面处理。支付宝小程序的脚本与客户端网关重叠，未叠加。"),
    "FleaMarket": Review("保留闲鱼的页面级处理，跳过可能影响支付宝、优酷和其他应用的通用规则。"),
    "MangoTV": Review("主规则已覆盖 da.mgtv.com 的子域名，跳过重复的逐域名规则。"),
    "WexinMiniPrograms": Review("使用小程序各自的接口，公众号文章处理交给独立模块。"),
    "DiDi": Review("滴滴与滴滴出行共享首页和活动请求，保留按路径处理的版本，避免再执行一组首页脚本。"),
    "Douyu": Review("斗鱼直播和斗鱼共享开屏接口，保留原有直播处理，跳过应用检查更新接口。"),
    "ChaoXingStudy": Review("对学习通配置做字段级处理，避免拒绝整个应用配置请求。"),
    "YunmaiScale": Review("好轻覆盖云麦同一个广告路径，另有首页与弹窗处理。"),
    "Zhibo8": Review("对直播吧的配置只清理广告字段，保留启动所需的配置。"),
    "DragonRead": Review("保留番茄小说的开屏与广告素材处理，跳过额外的通用字节域名。", primary="fmz200"),
    "LuckinCoffee": Review("保留瑞幸广告位处理，避免直接屏蔽首页商品列表。", primary="fmz200"),
    "MyFriday": Review("保留课程表的定向请求规则，避免长期屏蔽固定 IP。", primary="fmz200"),
}


def review_for(name: str) -> Review | None:
    key = re.sub(r"_remove_ads$", "", PurePosixPath(name).stem, flags=re.I)
    return REVIEWS.get(key)


def _supplements(source: Candidate, review: Review) -> dict[str, list[str]]:
    """Confirm the donor still blocks each endpoint with the reviewed action."""
    domains = set()
    paths = []
    section = ""
    for line in source.text.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", "//", ";")):
            continue
        if line.startswith("["):
            section = line
            continue
        if section == "[Rule]":
            match = re.fullmatch(r"DOMAIN(?:-SUFFIX)?,\s*([^,]+),\s*REJECT(?:-DROP)?", line)
            if match:
                domains.add(match[1])
        elif section in {"[URL Rewrite]", "[Map Local]", "[Rewrite]"} or source.format == "quantumult":
            action = None
            if line.endswith(" - reject"):
                action = "reject"
            elif line.endswith(" url reject-200"):
                action = "empty"
            elif 'data="{}"' in line and "status-code=200" in line:
                action = "json"
            elif 'data=" "' in line and "status-code=200" in line:
                action = "space"
            elif line.endswith(" then reject_dict(200)"):
                action = "json"
            if action:
                paths.append((line.replace(r"\/", "/").replace(r"\.", "."), action))

    additions = {}
    for domain in review.domains:
        if domain not in domains:
            raise ValueError(f"{source.url} no longer rejects {domain}")
        additions.setdefault("[Rule]", []).append(f"DOMAIN, {domain}, REJECT-DROP")
    for host, path, action in review.paths:
        suffix = host.partition(".")[2]
        if not any(
            kind == action and (host + path.replace(r"\.", ".") in line
                               or ".*." + suffix + path.replace(r"\.", ".") in line)
            for line, kind in paths
        ):
            raise ValueError(f"{source.url} changed its handling of {host}{path}")
        pattern = "^https://" + re.escape(host) + path
        if not path.endswith("/"):
            pattern += r"(?:[/?]|$)"
        if action == "reject":
            additions.setdefault("[URL Rewrite]", []).append(f"{pattern} _ reject")
        else:
            data = {"json": "{}", "empty": "", "space": " "}[action]
            header = ' header="Content-Type:application/json"' if action == "json" else ""
            additions.setdefault("[Map Local]", []).append(
                f'{pattern} data-type=text data="{data}"{header} status-code=200'
            )
    return additions


def integrate(name: str, module: str, decision: dict, sources: dict[str, Candidate]) -> str:
    review = review_for(name)
    if not review or not (review.domains or review.paths):
        return module

    donors = [sources[alt["url"]] for alt in decision["alternatives"]
              if alt["upstream"] == review.supplement]
    if len(donors) != 1:
        raise ValueError(f"expected one {review.supplement} supplement for {name}")
    donor = donors[0]
    additions = _supplements(donor, review)
    lines = module.splitlines()
    hosts = {
        host.strip()
        for line in lines if line.startswith("hostname = %APPEND% ")
        for host in line.removeprefix("hostname = %APPEND% ").split(",")
    }
    for host, _, _ in review.paths:
        if host not in hosts:
            raise ValueError(f"{name} no longer decrypts {host}")
    for line in lines:
        match = re.match(r"^(DOMAIN(?:-SUFFIX)?),\s*([^,]+),", line)
        if not match:
            continue
        for domain in review.domains:
            if domain == match[2] or (match[1] == "DOMAIN-SUFFIX" and domain.endswith("." + match[2])):
                raise ValueError(f"{domain} already has a policy in {name}")

    if "[Map Local]" in additions and not any(l.startswith("#!requirement=") for l in lines):
        lines.insert(lines.index(""), "#!requirement=CORE_VERSION>=20")
    for section, rules in additions.items():
        if section not in lines:
            position = next((i for i, line in enumerate(lines) if line.startswith("[")), len(lines))
            lines[position:position] = [section, ""]
        position = lines.index(section) + 1
        lines[position:position] = [f"# Additional endpoints from {donor.upstream}: {donor.url}", *rules]

    decision["supplement"] = {
        "upstream": donor.upstream,
        "url": donor.url,
        "source_sha256": hashlib.sha256(donor.text.encode()).hexdigest(),
        "rules": [rule for rules in additions.values() for rule in rules],
    }
    return "\n".join(lines) + "\n"
