"""Editorial decisions. Files identify implementations, not publication paths."""

import re
from dataclasses import dataclass
from pathlib import PurePosixPath


@dataclass(frozen=True)
class Route:
    host: str
    path: str
    action: str
    # Use an explicit signature for a narrower match or an adapted response.
    match: str = ""
    evidence: str = ""
    include_http: bool = False


@dataclass(frozen=True)
class Part:
    file: str
    feature: str
    domains: tuple[str, ...] = ()
    routes: tuple[Route, ...] = ()
    # Remove the old handlers before installing their replacements.
    replaces: tuple[str, ...] = ()


@dataclass(frozen=True)
class Review:
    file: str
    reason: str
    feature: str = ""
    parts: tuple[Part, ...] = ()


def filter_array(field: str, predicate: str) -> str:
    return (
        f'if ({field} | type) == "array" then {field} |= '
        f'map(select(if type == "object" then ({predicate}) else true end)) else . end'
    )


REVIEWS = {
    "CaixinMedia": Review(
        "CaixinMedia_remove_ads.lpx", "财新网与财新的开屏脚本命中同一请求。保留新闻正文和音频页的处理，另外屏蔽专用推广域名。",
        "开屏、新闻正文和财新 FM",
        (Part("Caixin.sgmodule", "专用推广域名", ("promote.caixin.com",)),),
    ),
    "TaobaoTravel": Review(
        "TaobaoTravel_remove_ads.lpx", "飞猪按开屏和推荐接口过滤，活动素材只匹配指定请求，不拦截整个阿里图片目录。",
        "开屏、优惠券和个人页推荐",
        (Part("Fliggy.sgmodule", "旅行活动推广素材", routes=(
            Route("acs.m.taobao.com", r"/gw/mtop\.trip\.activity\.querytmsresources/1\.0\?type=originaljson", "gif"),
        )),),
    ),
    "FlyerTea": Review("FlyerTea_remove_ads.lpx", "飞客茶馆和飞客的广告接口重合。用论坛和签到页的定向处理，跳过旧 IP 与共享图片目录。"),
    "KanTianXia": Review("KanTianXia.sgmodule", "采用完整的 index 开屏路径和弹窗请求，跳过旧版缺少字母的 inde 路径。"),
    "GameTime": Review(
        "GameTime.sgmodule", "保留游戏时光的文章去广告。启动接口只清除广告字段，保留配置和返回状态。",
        "文章页广告开关",
        (Part("vgTime.sgmodule", "开屏广告字段", routes=(
            Route("app02.vgtime.com:8080", r"/vgtime-app/api/v2/init/ad\.json",
                  'if (.data | type) == "object" and (.data | has("ad")) then .data.ad = null else . end',
                  evidence="vgtime.js", include_http=True),
        ), replaces=("app02.vgtime.com:8080/vgtime-app/api/v2/init/ad.json$",)),),
    ),
    "NetEaseYanxuan": Review(
        "NetEaseYanxuan.sgmodule", "开屏素材归入严选模块，不再由京东金融和网易新闻处理同一请求。",
        "应用弹窗和活动素材",
        (Part("JDFinance.sgmodule", "严选开屏素材", routes=(
            Route("support.you.163.com", r"/xhr/boot/getBootMedia\.json", "reject"),
        )),),
    ),
    "Weibo": Review(
        "Weibo_remove_ads.lpx",
        "首页只保留关注和推荐。信息流沿用逐页处理，混合评论只过滤广告标记，签到页和预加载单独处理。跳过轻享版、改图标和跨应用规则。",
        "开屏、信息流、微博详情和视频",
        (
            Part("WeiBo.sgmodule", "广告素材、混合评论和详情评论", (
                "ad.weibo.com", "adimg.vue.weibo.com", "adpinpai.video.weibocdn.com",
            ), (
                Route("api.weibo.cn", r"/2/comments/mix_comments\?",
                      filter_array(".datas", '.adType != "广告"'),
                      r"m?api.weibo.c(n|om)/2/comments/mix_comments\?", "weibo_ads.js"),
                Route("api.weibo.cn", r"/2/statuses/container_detail_mix\?",
                      filter_array(".items", '(.commentAdType | not) or .commentAdType == 0 or .commentAdType == ""'),
                      r"m?api.weibo.c(n|om)/2/statuses/(container_detail_comment|container_detail_mix)\?", "weibo_ads.js"),
            )),
            Part("WeiboAds.conf", "广告预加载和签到页卡片", routes=(
                Route("api.weibo.cn", "/2/ad/preload", "json", r"api.weibo.cn/\d/ad/preload"),
                Route("api.weibo.cn", "/2/ug/checkin/stream", filter_array(".items", '.category != "card" or (.data.ad_state != 1 and .data.mblogtypename != "广告")'),
                      r"api.weibo.cn/\d/ug/checkin/stream", '.items |= map(select(.category != "card"))'),
            )),
        ),
    ),
    "Amap": Review(
        "Amap_remove_ads.lpx",
        "地图、打车和地点详情按字段处理。开屏和广告归因仅在已有的高德域名生效，保留导航资源与定位服务。",
        "地图首页、搜索、打车和地点详情",
        (
            Part("AutoNavi.sgmodule", "独立广告素材服务", ("optimus-ads.amap.com",)),
            Part("AmapAds.conf", "旧版开屏和广告归因", routes=(
                Route("m5.amap.com", "/ws/aos/alimama/splash_screen", "empty", ".*.amap.com/ws/aos/alimama/splash_screen"),
                Route("m5.amap.com", "/ws/asa/ads_attribution", "reject", ".*.amap.com/ws/asa/ads_attribution"),
            )),
        ),
    ),
    "FleaMarket": Review(
        "FleaMarket_remove_ads.lpx",
        "首页和搜索保留按卡片过滤。商品推荐只移除 mamaAD，购买页保留其他字段。圈子横幅单独清理，不影响其他阿里应用。",
        "开屏、商品信息流和搜索",
        (
            Part("XianYu.sgmodule", "群组和圈子的横幅", routes=(
                Route("acs.m.goofish.com", r"/gw/mtop\.taobao\.idle\.group\.myself\.banner/",
                      'if (.data.bannerList | type) == "array" then .data.bannerList = [] else . end',
                      evidence=".data.bannerList = []"),
                Route("acs.m.goofish.com", r"/gw/mtop\.taobao\.idle\.circle\.myself\.banner/1\.0",
                      'if (.data.bannerList | type) == "array" then .data.bannerList = [] else . end',
                      evidence=".data.bannerList = []"),
            )),
            Part("GoofishAds.conf", "商品推荐、购买页和广告曝光", routes=(
                Route("acs.m.goofish.com", r"/gw/mtop\.taobao\.idle\.item\.recommend\.list/",
                      filter_array(".data.cardList", '.cardData.bizType != "mamaAD"'),
                      "(g-)?acs.m.goofish.com/gw/mtop.taobao.idle.item.recommend",
                      '.data.cardList |= map(select(.cardData.bizType != "mamaAD"))'),
                Route("acs.m.goofish.com", r"/gw/mtop\.taobao\.idle\.item\.buy\.feeds/",
                      'if (.data.sections | type) == "array" then del(.data.sections) else . end',
                      "(g-)?acs.m.goofish.com/gw/mtop.taobao.idle.item.buy.feeds", "del(.data.sections)"),
                Route("acs.m.goofish.com", r"/gw/mtop\.idle\.ad\.expose", "empty",
                      "(g-)?acs.m.goofish.com/gw/mtop.idle.ad.expose"),
            ), replaces=(
                "acs.m.goofish.com/gw/mtop.taobao.idle.item.recommend.list/",
                "acs.m.goofish.com/gw/mtop.taobao.idle.item.buy.feeds/",
            )),
        ),
    ),
    "Keep": Review(
        "Keep_remove_ads.lpx",
        "信息流和训练页保留现有筛选。单独清理个人页浮层、广告预加载和会员引导，不拦截升级与训练配置。",
        "开屏、训练首页和搜索",
        (
            Part("Keep.sgmodule", "个人页浮层", routes=(
                Route("api.gotokeep.com", r"/athena/v\d/people/my$",
                      'if (.data.floatingInfo | type) == "object" then .data.floatingInfo = {} else . end',
                      evidence="keep.js"),
            )),
            Part("KeepAds.conf", "预加载和会员弹窗", routes=(
                Route("api.gotokeep.com", r"/ads/v\d/ads/preload", "empty"),
                Route("api.gotokeep.com", r"/kprime/v\d/popups/primeGuide", "empty"),
            )),
        ),
    ),
    "CosmosPodcast": Review(
        "CosmosPodcast_remove_ads.lpx",
        "发现页按类型去横幅。开屏、分类和搜索只匹配推广接口，保留正常分类与相关单集。运营位只清空列表。",
        "发现页横幅和单集摘要",
        (
            Part("XiaoYuZhouAds.conf", "开屏、搜索预设和每日推荐", routes=(
                Route("api.xiaoyuzhoufm.com", r"/v\d/flash-screen/list", "empty"),
                Route("api.xiaoyuzhoufm.com", r"/v\d/search/get-express", "empty"),
                Route("api.xiaoyuzhoufm.com", r"/v\d/search/get-preset", "empty"),
                Route("api.xiaoyuzhoufm.com", r"/v\d/category/list-daily-suggestion", "empty"),
            ), replaces=(
                r"api.xiaoyuzhoufm.com/v\d/flash", r"api.xiaoyuzhoufm.com/v\d/search/get",
                r"api.xiaoyuzhoufm.com/v\d/category",
            )),
            Part("XiaoYuZhou.sgmodule", "运营资源列表", routes=(
                Route("api.xiaoyuzhoufm.com", "/v1/operation-resource/list",
                      'if (.data | type) == "array" then .data = [] else . end',
                      "api.xiaoyuzhoufm.com/v1/(related-episode|operation-resource)/list", ".data = []"),
            )),
        ),
    ),
    "Taopiaopiao": Review(
        "Taopiaopiao_remove_ads.lpx",
        "首页保留正常场次和标签。开屏与预加载只改返回值，保留网关状态和错误信息。独立广告查询另行拦截。",
        "首页、轮播图和弹窗",
        (
            Part("TaoPiaoPiaoAds.conf", "加载横幅和预加载广告", routes=(
                Route("acs.m.taobao.com", r"/gw/mtop\.film\.mtopadvertiseapi\.queryloadingbanner",
                      'if (.data.returnValue | type) == "object" then .data.returnValue = {} else . end',
                      evidence=".data.returnValue={}"),
                Route("acs.m.taobao.com", r"/gw/mtop\.film\.independentadvertiseapi\.querypreloadadvertise",
                      'if (.data.returnValue | type) == "array" then .data.returnValue = [] else . end',
                      evidence=".data.returnValue=[]"),
            )),
            Part("Taopiaopiao.sgmodule", "独立广告查询", routes=(
                Route("acs.m.taobao.com", r"/gw/mtop\.film\.mtopadvertiseapi\.queryadvertise/",
                      "reject", "acs.m.taobao.com/gw/mtop.film.mtopadvertiseapi.(queryadvertise|queryloadingbanner)/"),
            )),
        ),
    ),
    "OraySunlogin": Review(
        "Sunflower.sgmodule",
        "按素材标识分别处理开屏、设备页和免费版推广，保留远控连接与设备列表。",
        "开屏和设备页推广",
        (Part("OraySunlogin_remove_ads.lpx", "免费版设备页素材", routes=(
            Route("client-api-v2.oray.com", r"/materials/SLCC_iOS_DEVICE_FREE\?", "json"),
        )),),
    ),
    "ColorfulClouds": Review(
        "ColorfulClouds_remove_ads.lpx",
        "活动与消息沿用原有处理。配置响应仅清空弹窗，保留天气预警、操作入口和会员信息。",
        "首页、消息和工具栏",
        (Part("CaiYunAds.conf", "天气页配置弹窗", routes=(
            Route("starplucker.cyapi.cn", r"/v\d/config/cypage",
                  'if (.popups | type) == "array" then .popups = [] else . end', evidence="caiyun_json.js"),
        )),),
    ),
    "Zhihu": Review(
        "Zhihu_remove_ads.lpx",
        "回答、评论和信息流按字段处理。移动网页版单独拦截横幅，客户端同时拦截气泡展示和配置，保留搜索结果。",
        "信息流、回答和评论",
        (Part("Zhihu.sgmodule", "移动网页版横幅和气泡配置", routes=(
            Route("www.zhihu.com", "/commercial_api/banners_v3/mobile_banner", "reject"),
            Route("api.zhihu.com", "/content-distribution-core/bubble/common/settings", "json"),
        )),),
    ),
    "BaiduNetDisk": Review(
        "BaiduNetDisk_remove_ads.lpx",
        "保留网盘活动和开屏处理，广告交易与旧版广告接口分别匹配，避免误伤其他文件请求。",
        "开屏、首页卡片和传输页",
        (Part("BaiduNetdisk.sgmodule", "网盘广告接口", routes=(
            Route("pan.baidu.com", r"/rest/\d\.\d/pcs/adx", "reject"),
            Route("pan.baidu.com", r"/rest/2\.0/pcs/ad", "reject"),
        )),),
    ),
    "AutoHome": Review(
        "AutoHome_remove_ads.lpx", "过滤汽车之家广告素材域名，避免按关键词屏蔽整个图片服务。",
        "首页、社区和报价页",
        (Part("Autohome.sgmodule", "广告素材", ("adm0.autoimg.cn", "adm1.autoimg.cn", "adm2.autoimg.cn", "adm3.autoimg.cn")),),
    ),
    "Chelaile": Review(
        "Chelaile_remove_ads.lpx", "在车来了客户端的现有域名下过滤广告目录，保留到站和线路请求。",
        "开屏、首页和文章推荐",
        (Part("CheLaiLe.sgmodule", "广告请求", routes=(
            Route("api.chelaile.net.cn", r"/goocity/advert/", "reject"),
        )),),
    ),
    "DouBan": Review(
        "DouBan_remove_ads.lpx", "保留豆瓣电影和开屏处理，过滤专用广告图片域名，保留普通图片。",
        "开屏、信息流和搜索",
        (Part("Douban.sgmodule", "广告图片", ("ad.doubanio.com",)),),
    ),
    "FC_Box": Review(
        "FC_Box_remove_ads.lpx", "过滤丰巢客户端的广告接口，保留取件和微信小程序请求。",
        "弹窗、首页和生活服务",
        (Part("FengChao.sgmodule", "客户端广告", routes=(
            Route("consumer.fcbox.com", r"/v\d/ad/", "reject"),
        )),),
    ),
    "HUPU": Review(
        "HUPU_remove_ads.lpx", "保留赛事和社区页面处理，过滤虎扑广告交易域名，保留承载其他内容的 goblin 接口。",
        "开屏、首页和个人页",
        (Part("Hupu.sgmodule", "广告交易", ("adx.hupu.com", "adx-api.hupu.com")),),
    ),
    "Himalaya": Review(
        "Himalaya_remove_ads.lpx", "保留播放与首页响应处理，过滤喜马拉雅的两处广告服务，避免重叠脚本。",
        "开屏、播放器和首页",
        (Part("Ximalaya.sgmodule", "广告投放", ("ad.ximalaya.com", "adse-v2.ximalaya.com")),),
    ),
    "JD": Review(
        "JD_remove_ads.lpx", "保留京东客户端处理，仅过滤独立广告域名，避免影响商品图片。",
        "开屏和个人页推广",
        (Part("JD.com.sgmodule", "独立广告服务", ("ad.3.cn",)),),
    ),
    "KuGou": Review(
        "KuGou_remove_ads.lpx", "已有酷狗广告服务拦截，过滤专用素材域名，保留音乐下载域名。",
        "开屏、评论区和播放器",
        (Part("KuGouMusic.sgmodule", "广告素材", ("adsfile.bssdlbig.kugou.com",)),),
    ),
    "KuaiKanComic": Review(
        "KuaiKanComic_remove_ads.lpx", "快看与快看漫画的广告接口重合。保留客户端页面处理，再覆盖另一条广告路径。",
        "开屏、漫画和社区",
        (Part("KuaiKan.sgmodule", "漫画广告", routes=(
            Route("api.kkmh.com", r"/v\d/advertisement/", "space"),
        )),),
    ),
    "KuaiShou": Review(
        "KuaiShou_remove_ads.lpx", "过滤快手商业下载和广告服务，跳过整个第三方下载域名。",
        "开屏、视频流和底栏",
        (Part("Kuaishou.sgmodule", "商业下载和广告服务", ("cm.downloader.commercial.kuaishou.com", "cm.ad.gifshow.com")),),
    ),
    "Kuwo": Review(
        "Kuwo_remove_ads.lpx", "过滤酷我专用广告服务，跳过匹配范围更大的关键词规则。",
        "开屏、横幅和信息流",
        (Part("KuwoMusic.sgmodule", "专用广告服务", ("mobilead.kuwo.cn", "ad.kuwo.cn")),),
    ),
    "MojiWeather": Review(
        "MojiWeather_remove_ads.lpx", "保留天气页面处理，过滤墨迹开屏和广告素材域名，跳过整站 CDN。",
        "天气页、工具栏和时景",
        (Part("MojiWeather.sgmodule", "广告投放与开屏素材", ("ad.api.moji.com", "adlaunch.moji.com", "ads.mojicdn.com")),),
    ),
    "QQMusic": Review(
        "QQMusic.sgmodule", "按音乐广告接口和素材路径处理，补上备用与 QUIC 广告域名。跳过与其他腾讯应用共用的整站拦截和固定 IP。",
        "音乐广告接口和开屏素材",
        (Part("QQMusic_remove_ads.lpx", "备用和 QUIC 广告服务", ("tmeadbak.y.qq.com", "tmeadquic.y.qq.com")),),
    ),
    "QiDian": Review(
        "QiDian_remove_ads.lpx", "过滤起点客户端与书架广告，保留书籍推荐和阅读接口。",
        "每日导读、文末广告和搜索",
        (Part("QiDianReading.sgmodule", "客户端和书架广告", routes=(
            Route("magev6.if.qidian.com", r"/argus/api/v1/client/iosad", "reject"),
            Route("magev6.if.qidian.com", r"/argus/api/v1/bookshelf/getad", "reject"),
        )),),
    ),
    "QtingFM": Review(
        "QtingFM_remove_ads.lpx", "在 qtfm.cn 规则之外过滤蜻蜓旧域名下的广告、开屏和广告素材请求。",
        "开屏、信息流和相关推荐",
        (Part("QingTingFM.sgmodule", "旧版广告和开屏素材", ("ad.qingting.fm", "adlaunch.qingting.fm", "ad-cdn.qingting.fm")),),
    ),
    "RedPaper": Review(
        "RedPaper_remove_ads.lpx", "保留小红书信息流与开屏处理，过滤广告图片、视频分发和上报域名。",
        "开屏、信息流和图片水印",
        (Part("Xiaohongshu.sgmodule", "广告图片、视频和上报", ("ads-img-qc.xhscdn.com", "ads-video-al.xhscdn.com", "ads-video-qc.xhscdn.com", "t-ads.xiaohongshu.com")),),
    ),
    "SnailSleep": Review(
        "SnailSleep.sgmodule", "保留睡眠任务页面处理，过滤蜗牛睡眠独立广告域名。",
        "睡眠任务和屏幕广告",
        (Part("SnailSleep_remove_ads.lpx", "专用广告服务", ("ad.snailsleep.net",)),),
    ),
    "Snowball": Review(
        "Snowball_remove_ads.lpx", "保留雪球启动配置处理，另拦截独立广告服务。",
        "开屏、信息流和帖子",
        (Part("XueQiu.sgmodule", "广告投放", ("ad.xueqiu.com",)),),
    ),
    "Soul": Review(
        "Soul_remove_ads.lpx", "让精确广告域名优先于整站直连，过滤广告配置接口，保留聊天入口。",
        "开屏、话题和评论区",
        (Part("Soul.sgmodule", "广告配置", routes=(
            Route("ssp.soulapp.cn", r"/api/ad/config", "json"),
        )),),
    ),
    "TV_Assistant": Review(
        "TV_Assistant_remove_ads.lpx", "乐播投屏保留设备发现与投屏服务，仅过滤两个广告服务域名。",
        "开屏、热投榜和底栏",
        (Part("LeBoScreenCast.sgmodule", "投屏广告服务", ("ad.hpplay.cn", "adeng.hpplay.cn")),),
    ),
    "Taobao": Review(
        "Taobao_remove_ads.lpx", "本地生活接口只处理一次。另拦截广告投放服务，保留商品跳转和搜索网关。",
        "开屏和本地生活",
        (Part("Taobao.sgmodule", "淘宝广告投放", ("dsp.simba.taobao.com",)),),
    ),
    "Weixin_Official_Accounts": Review(
        "WeChatOfficialAccount.sgmodule", "商品推广按请求参数匹配。文章广告接口直接返回空对象，保留相关阅读和微信图片，只过滤相关搜索词。",
        "文章中的商品推广",
        (Part("Weixin_Official_Accounts_remove_ads.lpx", "文章广告和相关阅读搜索词", routes=(
            Route("mp.weixin.qq.com", r"/mp/getappmsgad\?", "json",
                  r"mp.weixin.qq.com/mp/(cps_product_info|getappmsgad|jsmonitor|masonryfeed|relatedarticle)\?"),
            Route("mp.weixin.qq.com", r"/mp/relatedsearchword", "json"),
        ), replaces=("mp.weixin.qq.com/mp/getappmsgad",)),),
    ),
    "XunLei": Review(
        "XunLei_remove_ads.lpx", "仅过滤迅雷广告投放域名，保留下载和会员图片服务。",
        "开屏、首页横幅和个人页",
        (Part("Thunder.sgmodule", "广告投放", ("adsp.xunlei.com",)),),
    ),
    "YouKu_Video": Review(
        "YouKu_Video_remove_ads.lpx", "过滤优酷移动广告服务，保留播放接口与其他应用共用的域名。",
        "开屏、播放和信息流",
        (Part("Youku.sgmodule", "移动端广告", ("ad.mobile.youku.com", "ad.api.3g.youku.com", "ad.api.mobile.youku.com")),),
    ),
    "iQiYi_Video": Review(
        "iQiYi_Video_remove_ads.lpx", "过滤爱奇艺移动广告域名，保留播放器对 cupid 的直连和响应处理。",
        "开屏、焦点图和搜索页",
        (Part("iQIYI.sgmodule", "移动端广告", ("ad.m.iqiyi.com",)),),
    ),
    "NeteaseCloudMusic": Review(
        "NeteaseCloudMusic_remove_ads.lpx",
        "播放与首页由一套可配置脚本处理。广告图片按专用域名拦截，避免叠加解密脚本或整站图片规则。",
        "播放广告和界面选项",
        (Part("NetEase.sgmodule", "云音乐广告图片", ("admusicpic.music.126.net",)),),
    ),
    "MailMaster": Review(
        "MailMaster_remove_ads.lpx",
        "邮箱配置只改指定字段，另拦截邮件广告。跳过同组文件中属于云音乐、新闻和公开课的规则。",
        "侧栏、个人页和签到提醒",
        (Part("NeteaseMailAds.conf", "邮箱大师广告", routes=(
            Route("appconf.mail.163.com", r"/mmad/master/get\.do", "empty"),
        )),),
    ),
    "ChinaUnicomAds": Review(
        "ChinaUnicomAds.conf",
        "分别处理首页推荐、搜索和欢迎页广告。跳过客户配置、账户列表、钱包和积分接口。",
        "首页推荐、搜索和个人页",
        (Part("ChinaUnicom.sgmodule", "欢迎页与首页广告", routes=(
            Route("m.client.10010.com", "/uniAdmsInterface/(getHomePageAd|getWelcomeAd)", "gif"),
        )),),
    ),
    "WPForum": Review(
        "WPForum_remove_ads.lpx",
        "威锋首页轮播保留非推广内容，另过滤消息中心广告，避免重复处理信息流。",
        "开屏、轮播图和信息流",
        (Part("WeiPhone.sgmodule", "消息中心广告", routes=(
            Route("api.wfdata.club", r"/v\d/yesfeng/infoCenterAd", "reject", r"api.wfdata.club/v\d/yesfeng/(infoCenterAd|yesList)"),
        )),),
    ),
    "Baidu_input_method": Review(
        "Baidu_input_method_remove_ads.lpx",
        "开屏、词库和面板分别处理。另拦截活动广告，保留热更新与通用图片服务。",
        "开屏、词库和键盘面板",
        (Part("BaiduInputMethod.sgmodule", "活动广告", routes=(
            Route("mime.baidu.com", "/v5/activity/advertisementnonrealtime", "reject"),
        )),),
    ),
    "GuideRank": Review(
        "GuideRank_remove_ads.lpx", "将地区开屏、活动弹窗和榜单推广分开处理，保留城市信息。",
        "分类横幅和榜单推广",
        (Part("GaiDePaiHang.sgmodule", "按城市投放的开屏广告", routes=(
            Route("zone.guiderank-app.com", r"/guiderank-web/app/ad/listLaunchADByCity\.do", "reject"),
        )),),
    ),
    "XiaomiSpeaker": Review(
        "XiaomiSpeaker_remove_ads.lpx", "小爱音箱的首页、用户中心和弹窗按路径分开处理，限定在已有营销域名。",
        "开屏和应用内横幅",
        (Part("XiaoAiSpeaker.sgmodule", "用户中心付费引导和弹窗", routes=(
            Route("marketing-aibox.v.mitvos.com", "/payGuide/userCenter", "reject", "(info.mina.xiaoaisound|marketing-aibox.v.mitvos).com/payGuide/userCenter"),
            Route("marketing-aibox.v.mitvos.com", "/popup", "json", "(info.mina.xiaoaisound|marketing-aibox.v.mitvos).com/popup"),
        )),),
    ),
    "YiKaoBang": Review(
        "YiKaoBang_remove_ads.lpx", "医考帮的开屏和首页广告分开处理，保留版本检查。",
        "横幅、弹窗和首页挂件",
        (Part("YiKaoBang.sgmodule", "首页小广告", routes=(
            Route("api.yikaobang.com.cn", "/client/main/homePageSmallAd", "reject"),
        )),),
    ),
    "PinDuoDuo": Review(
        "PinDuoDuo_remove_ads.lpx", "在首页和订单处理之外拦截开屏接口，保留活动商品列表。",
        "底栏、会场和取件页",
        (Part("Pinduoduo.sgmodule", "开屏广告", routes=(
            Route("api.pinduoduo.com", "/api/cappuccino/splash", "reject", "api.(pinduoduo|yangkeduo).com/api/cappuccino/splash"),
        )),),
    ),
    "iReader": Review(
        "iReader_remove_ads.lpx", "书城和频道配置按字段过滤，开屏和旧版广告单独处理，不影响封面图。",
        "书城、朗读页和弹窗",
        (Part("iReader.sgmodule", "开屏与旧版广告", routes=(
            Route("ih2.ireader.com", "/zyapi/self/screen/ad", "space"),
            Route("ih2.ireader.com", "/zycl/api/ad/", "space"),
        )),),
    ),
    "YoudaoDict": Review(
        "YoudaoDict_remove_ads.lpx", "开屏和工具栏单独处理，另过滤优惠券推广，保留词典搜索与课程入口。",
        "开屏、弹窗和工具栏",
        (Part("NetEaseYoudaoDictionary.sgmodule", "优惠券推广", routes=(
            Route("dict.youdao.com", "/vip/activity/couponinfo", "json"),
        )),),
    ),

    # Overlapping implementations where a second handler would conflict or broaden scope.
    "12306": Review("12306_remove_ads.lpx", "广告列表保留返回结构，还可处理购票网关。未采用按广告位伪造素材的脚本。"),
    "51Job": Review("51Job_remove_ads.lpx", "保留职位详情与首页广告过滤，避免整批拦截招聘图片及市场活动接口。"),
    "Aiinquiry": Review("Aiinquiry_remove_ads.lpx", "按横幅和弹窗接口过滤，保留设备配置请求。"),
    "AliYunDrive": Review("AliYunDrive_remove_ads.lpx", "两份方案覆盖相同的首页组件和新手引导，沿用同一路径的单个脚本。"),
    "BabyTree": Review("BabyTree_remove_ads.lpx", "按首页活动、搜索和信息流处理，避免拦截整组育儿图片与统计服务。"),
    "BaiduMap": Review("BaiduMap_remove_ads.lpx", "广告入口、打车弹窗和用户页分别处理。跳过整个地图服务域名和按尺寸匹配图片的规则。"),
    "BaiduPhoto": Review("BaiduPhoto_remove_ads.lpx", "保留相册配置的字段过滤，不扩大到其他网盘域名。"),
    "BaiduTranslate": Review("BaiduTranslate_remove_ads.lpx", "只处理翻译应用的启动和课程推荐，输入法的活动广告归入独立模块。"),
    "BaiduWenku": Review("BaiduWenku_remove_ads.lpx", "文库广告接口已经覆盖，另有热词、弹窗与推荐过滤。"),
    "Beike": Review("Beike_remove_ads.lpx", "开屏和活动配置已经覆盖，同时保留个人页与房源推荐处理。"),
    "BiliComic": Review("BiliComic_remove_ads.lpx", "保留漫画开屏、活动入口和漫画列表的定向处理，避免按图片尺寸拒绝封面。"),
    "Bilibili": Review("Bilibili_remove_ads.lpx", "保留可选空降、评论优化和二进制响应处理。避免另一套开屏和播放重写覆盖这些设置。"),
    "BingSimplify": Review("BingSimplify.conf", "精简首页资讯和天气组件，跳过整个统计域名的拦截。"),
    "BitqiuPan": Review("BitqiuPan_remove_ads.lpx", "推广引导接口已覆盖，还处理活动链接与引导页。"),
    "BodianMusic": Review("BodianMusic_remove_ads.lpx", "处理首页、播放广告和会员横幅，跳过带固定活动年份的网页规则。"),
    "BooHee": Review("BooHee_remove_ads.lpx", "首页气泡和搜索接口重合，优先保留可直接处理的响应字段，避免多次运行脚本。"),
    "Cainiao": Review("Cainiao_remove_ads.lpx", "保留菜鸟客户端的页面处理。支付宝小程序的脚本与客户端网关重叠，未叠加。"),
    "CatEarFM": Review("CatEarFM_remove_ads.lpx", "启动页已有规则，同时处理横幅、弹窗与推荐。"),
    "ChaoXingStudy": Review("ChaoXingStudy_remove_ads.lpx", "对学习通配置做字段级处理，避免拒绝整个应用配置请求。"),
    "CoolApk": Review("CoolApk_remove_ads.lpx", "帖子、回复和首页按字段清理。链接跳转与去广告分开处理。"),
    "Daily": Review("Daily_remove_ads.lpx", "推栏只删除启动配置里的两项开屏字段，保留服务器地址映射。"),
    "Damai": Review("Damai_remove_ads.lpx", "欢迎页已有处理，不干预淘宝共享的网络调度。"),
    "Dewu": Review("Dewu_remove_ads.lpx", "广告接口已覆盖，保留商品图片所在的资源目录。"),
    "DiDi": Review("DiDi_remove_ads.lpx", "滴滴与滴滴出行共享首页和活动请求，保留按路径处理的版本，避免再执行一组首页脚本。"),
    "DingdongMaicai": Review("DingdongMaicai_remove_ads.lpx", "首页弹窗和会员广告已有规则，不扩展到其他网关和下单请求。"),
    "Dlabel": Review("Dlabel_remove_ads.lpx", "在启动配置阶段移除推广，避免额外解密对象存储域名。"),
    "Douyu": Review("Douyu_remove_ads.lpx", "斗鱼直播和斗鱼共享开屏接口，保留原有直播处理，跳过应用检查更新接口。"),
    "DragonRead": Review("FanQieNovel.sgmodule", "保留番茄小说的开屏与广告素材处理，跳过额外的通用字节域名。"),
    "EasyCharge": Review("EasyCharge_remove_ads.lpx", "优先处理广告接口，避免拦截仅对应一批历史素材的固定路径。"),
    "EtouchEcalendar": Review("EtouchEcalendar_remove_ads.lpx", "保留日历页面的定向处理，不引入其他日历应用及通用统计域名。"),
    "FenBi": Review("FenBi_remove_ads.lpx", "覆盖课程与首页横幅。不引入依靠固定日期隐藏素材的旧版题库脚本。"),
    "FinanceNews": Review("FinanceNews_remove_ads.lpx", "按广告与热搜接口处理，保留共享素材下载。"),
    "GaoDing": Review("GaoDing_remove_ads.lpx", "按开屏、对话框和模板页面处理，避免增加独立投放域名的解密。"),
    "HantingHotels": Review("HantingHotels_remove_ads.lpx", "使用当前首页和酒店列表的规则，跳过旧域名的任意端口匹配。"),
    "HeartideBrainWave": Review("HeartideBrainWave_remove_ads.lpx", "启动配置已有处理，并覆盖助眠、发现和个人页广告。"),
    "Huxiu": Review("Huxiu_remove_ads.lpx", "保留广告配置和文章相关推荐处理，不增加其他业务域名。"),
    "IThome": Review("IThome_remove_ads.lpx", "保留可单独控制横幅和置顶的脚本，避免重复修改首页列表。"),
    "JiaKaoBaoDian": Review("JiaKaoBaoDian_remove_ads.lpx", "按广告接口和首页推荐位处理，不按文件名片段过滤共享素材。"),
    "JiaXiaoDrive": Review("JiaXiaoDrive_remove_ads.lpx", "保留当前广告竞价与弹窗规则，不扩展到历史域名的跳转服务。"),
    "Jin10Data": Review("Jin10Data_remove_ads.lpx", "按版本处理广告和搜索热词，避免过宽的广告前缀。"),
    "KuaiDi100": Review("KuaiDi100_remove_ads.lpx", "按快递页面处理，跳过共享营销域名与跨应用的小程序规则。"),
    "LOL_Bible": Review("LOL_Bible_remove_ads.lpx", "处理赛事与搜索推广，不按年份屏蔽通用图片。"),
    "LZMH": Review("LZMH_remove_ads.lpx", "漫画广告位和配置已覆盖，保留正常的网络协议协商。"),
    "Line": Review("Line_remove_ads.lpx", "过滤广告位与素材，不重复添加已覆盖的广告服务。"),
    "LuckinCoffee": Review("LuckinCoffee.sgmodule", "保留瑞幸广告位处理，避免直接屏蔽首页商品列表。"),
    "MaFengWo": Review("MaFengWo_remove_ads.lpx", "保留首页与个人页处理，不拦截版本更新或全部推送设置。"),
    "MaiMai": Review("MaiMai_remove_ads.lpx", "信息流、评论和礼物提示匹配相同，沿用一套响应处理。"),
    "MangoTV": Review("MangoTV_remove_ads.lpx", "主规则已覆盖 da.mgtv.com 的子域名，跳过重复的逐域名规则。"),
    "MeetYou": Review("MeetYou_remove_ads.lpx", "专用广告域名已覆盖，跳过共享配置和上报请求的重复脚本。"),
    "MeiTu": Review("MeiTu_remove_ads.lpx", "广告服务已按域名拦截，保留初始化响应中的非广告配置。"),
    "MeituMYXJ": Review("MeituMYXJ_remove_ads.lpx", "只处理美颜相机首页与弹窗，跳过共享广告标识域名。"),
    "Meizhixiuxing": Review("Meizhixiuxing_remove_ads.lpx", "首页接口已覆盖，并处理开屏、搜索和个人页的推广。"),
    "MrHema": Review("MrHema_remove_ads.lpx", "保留客户端页面、地址和门店接口的局部处理，不重复改写同一网关。"),
    "MyFriday": Review("ChaoJiKeChengBiao.sgmodule", "保留课程表的定向请求规则，避免长期屏蔽固定 IP。"),
    "NetEaseGodlike": Review("NetEaseGodlike_remove_ads.lpx", "启动配置由脚本处理，避免用固定数组下标删除可能变化的条目。"),
    "NeteaseNews": Review("NeteaseNews_remove_ads.lpx", "只保留新闻、开屏与搜索处理，拆出原文件中云音乐、邮箱和严选的规则及解密域名。"),
    "PICC_Insurance": Review("PICC_Insurance_remove_ads.lpx", "头条、开屏和推荐路径已覆盖，同时处理首页与个人页配置。"),
    "PerfectWorldEsport": Review("PerfectWorldEsport_remove_ads.lpx", "推广配置已覆盖，另有热搜处理。"),
    "PuPuMall": Review("PuPuMall_remove_ads.lpx", "处理横幅和消息中的推广，保留正常的域名解析。"),
    "QQKSong": Review("QQKSong_remove_ads.lpx", "在广告服务与配置阶段处理，不增加对共享图片域名的解密。"),
    "Qbb": Review("Qbb_remove_ads.lpx", "已处理广告接口和卡片配置，保留原有页面响应脚本。"),
    "QuarkBrowser": Review("QuarkBrowser_remove_ads.lpx", "首页配置只清理相关字段，不重复运行脚本或扩展到 UC 浏览器。"),
    "Reddit": Review("Reddit_remove_ads.lpx", "两个 GraphQL 域名由一条原生规则处理，省去重复遍历回复和推荐内容的脚本。"),
    "SF-Express": Review("SF-Express_remove_ads.lpx", "广告目录已覆盖信息流接口，保留原有首页配置与积分商城处理。"),
    "SevenCat": Review("SevenCat_remove_ads.lpx", "只使用小说应用内的开屏和书城规则，不扩大到共用的激励视频服务。"),
    "ShandongSchool": Review("ShandongSchool_remove_ads.lpx", "保留校园应用内的广告位处理，不按固定的广告 SDK 版本匹配。"),
    "ShuQiCenterReader": Review("ShuQiCenterReader_remove_ads.lpx", "阅读页和封面处理限定在书旗，跳过跨应用的广告 SDK 和图片域名。"),
    "SodaMusic": Review("SodaMusic_remove_ads.lpx", "播放页与个人页已按字段清理，不额外删除固定位置的菜单项或拦截通用字节域名。"),
    "Spotify": Review("Spotify_remove_ads.lpx", "保留脚本参数与协议响应处理，避免叠加播放请求脚本。"),
    "Tieba": Review("Tieba_remove_ads.lpx", "保留可配置的贴吧协议处理，避免多个脚本重复解码相同的帖子和评论。"),
    "TubeMax": Review("TubeMax_remove_ads.lpx", "广告素材路径已覆盖，不重复拦截同一服务。"),
    "Tumblr": Review("Tumblr_remove_ads.lpx", "过滤应用配置内的广告，保留可能承载用户内容的媒体域名。"),
    "Umetrip": Review("UmetripAds.conf", "墨鱼专版覆盖 startup 和 umestartup 的 HTTPS 接口，按请求类型清理广告，并拦截广告目录下的图片。"),
    "VideoGo": Review("VideoGo_remove_ads.lpx", "应用广告接口已覆盖，同时处理横幅与标签配置。"),
    "WaCaiJiZhang": Review("Wacai_remove_ads.lpx", "横幅目录覆盖两个旧路径，保留活动过滤。两个历史地址使用同一套规则。"),
    "Weidian": Review("Weidian_remove_ads.lpx", "开屏已覆盖，另有弹窗及商品推荐位的处理。"),
    "WexinMiniPrograms": Review("WexinMiniPrograms_Remove_ads.lpx", "使用小程序各自的接口，公众号文章处理交给独立模块。"),
    "WutaCamera": Review("WutaCamera_remove_ads.lpx", "广告树已处理，不另外解密缓存资源服务器。"),
    "XiaChuFang": Review("XiaChuFang_remove_ads.lpx", "广告接口和食谱页分别处理，跳过依赖历史日期的图片规则。"),
    "XiaoCan": Review("XiaoCan_remove_ads.lpx", "广告请求与主题配置重合，保留原有的客户端规则。"),
    "YiSchool": Review("YiSchool_remove_ads.lpx", "广告目录已包含启动广告，应用列表按字段清理。"),
    "YouTube": Review("YouTube_remove_ads.lpx", "使用 Maasea 的响应脚本过滤信息流和播放器。通过接口配置停用 initplayback，让片头广告随播放器响应一起过滤，无需解密视频流量。由 Surge 在本地处理中插广告请求，不向第三方转发播放请求。"),
    "YunmaiScale": Review("YunmaiScale_remove_ads.lpx", "好轻覆盖云麦同一个广告路径，另有首页与弹窗处理。"),
    "Zhibo8": Review("Zhibo8_remove_ads.lpx", "对直播吧的配置只清理广告字段，保留启动所需的配置。"),
    "ZhuanZhuan": Review("ZhuanZhuan_remove_ads.lpx", "保留开屏、弹窗与信息流过滤，不重复改写商品列表。"),
    "ZuiYou": Review("ZuiYou_remove_ads.lpx", "保留广告目录和横幅配置处理，不额外拦截整个 API 主机。"),
    "iMaiCai": Review("iMaiCai_remove_ads.lpx", "开屏与运营接口重合，保留分类横幅和个人页推广处理。"),
    "miHoYoBBS": Review("miHoYoBBS_remove_ads.lpx", "按启动配置和搜索推荐位处理，避免按图片文件名匹配。"),
    "mobileClouds": Review("mobileClouds_remove_ads.lpx", "保留广告投放响应处理，不引入旧端口和用户卡片配置的拦截。"),
    "smzdm": Review("smzdm_remove_ads.lpx", "会员页、详情页和推荐流采用字段过滤，不重复执行脚本或屏蔽电商共享域名。"),
}


def review_for(name: str) -> Review | None:
    key = re.sub(r"_remove_ads$", "", PurePosixPath(name).stem, flags=re.I)
    return REVIEWS.get(key)
