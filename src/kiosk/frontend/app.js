/* kiosk-suite 前端交互
 *
 * 安全基线（对应审查报告 V4 / V3）：
 *   1. 渲染外部数据一律用 textContent / createElement，全文件不存在 innerHTML；
 *   2. 同源之外不做任何导航 —— 页面也不提供跳转入口，Python 侧另有 decide-policy 兜底；
 *   3. 页面 → Python 只发白名单命令（lookup / print / card / refresh / showKeyboard / hideKeyboard / requestExit）；
 *      退出 PIN 只负责收集输入，是否放行由 Python 侧常量时间比对后决定；
 *   4. 所有字段先做类型与长度收敛，再交出去；
 *   5. 扫码枪输入按纯文本处理，绝不当 URL 使用。
 */

(function () {
  "use strict";

  var handlers = (window.webkit && window.webkit.messageHandlers)
    ? window.webkit.messageHandlers.kiosk
    : null;

  var LOOKUP_TIMEOUT = 9000;    // 前端兜底超时，避免"按钮永远灰着"
  var EXIT_TIMEOUT = 8000;      // 退出 PIN 校验兜底超时
  var pendingTimer = null;
  var exitBusy = false;
  var exitTimer = null;
  var exitPreviousInput = null;

  /* 屏保状态：播放列表由 Python 下发（本地缓存后的 file:// 地址） */
  var ss = {
    enabled: false,
    idleMs: 120000,
    items: [],
    index: 0,
    active: false,
    idleTimer: null,
    rotateTimer: null,
    lastActivity: 0
  };

  function $(id) {
    return document.getElementById(id);
  }

  function setText(el, value) {
    if (el) {
      el.textContent = value === null || value === undefined ? "" : String(value);
    }
  }

  function send(cmd, data) {
    if (!handlers || typeof handlers.postMessage !== "function") {
      return false;
    }
    try {
      handlers.postMessage(JSON.stringify({ cmd: cmd, data: data || {} }));
      return true;
    } catch (err) {
      return false;
    }
  }

  function clampText(value, maxLength) {
    if (value === null || value === undefined) {
      return "";
    }
    return String(value).slice(0, maxLength);
  }

  /* ---------------- 时钟 ---------------- */
  function tickClock() {
    var now = new Date();
    var parts = [now.getHours(), now.getMinutes(), now.getSeconds()].map(function (n) {
      return n < 10 ? "0" + n : String(n);
    });
    setText($("clock"), parts.join(":"));
    setText($("ss-clock"), parts[0] + ":" + parts[1]);
  }

  /* ---------------- 系统信息 ---------------- */
  function renderSystem(payload) {
    if (!payload || typeof payload !== "object") {
      return;
    }

    var load = payload.load;
    var ring = $("load-ring");
    if (ring) {
      var pct = typeof load === "number" ? Math.max(0, Math.min(load, 100)) : 0;
      ring.style.setProperty("--pct", pct.toFixed(1));
    }
    setText($("load-val"), typeof load === "number"
      ? String(Math.round(Math.max(0, Math.min(load, 100))))
      : "--");

    var mem = payload.mem;
    var fill = $("mem-fill");
    if (fill) {
      var memPct = typeof mem === "number" ? Math.max(0, Math.min(mem, 100)) : 0;
      fill.style.width = memPct.toFixed(0) + "%";
      fill.className = "bar-fill" + (memPct >= 90 ? " err" : (memPct >= 75 ? " warn" : ""));
    }
    setText($("mem-val"), typeof mem === "number" ? mem + "%" : "--%");

    setText($("uptime"), clampText(payload.uptime, 12) || "--:--:--");
    setText($("net-val"), typeof payload.net === "number"
      ? payload.net.toFixed(2) + " Mb/s" : "-- Mb/s");
    setText($("iface-val"), typeof payload.net_ifaces === "number"
      ? String(payload.net_ifaces) : "--");
  }

  /* ---------------- 设备列表 ---------------- */
  var STATUS_TEXT = {
    ok: "正常",
    busy: "使用中",
    warn: "需关注",
    error: "故障",
    unavailable: "不可用"
  };

  function renderPeripherals(list) {
    var host = $("dev-list");
    if (!host) {
      return;
    }
    while (host.firstChild) {
      host.removeChild(host.firstChild);
    }

    if (!Array.isArray(list) || list.length === 0) {
      var empty = document.createElement("li");
      empty.className = "dev-empty";
      empty.textContent = "未启用外设探测";
      host.appendChild(empty);
      return;
    }

    list.slice(0, 12).forEach(function (device) {
      var status = STATUS_TEXT[device.status] ? device.status : "unavailable";

      var item = document.createElement("li");

      var kind = document.createElement("span");
      kind.className = "dev-kind";
      kind.textContent = clampText(device.kind, 12) || "设备";

      var name = document.createElement("span");
      name.className = "dev-name";
      name.textContent = clampText(device.name, 40) || "—";

      var tag = document.createElement("span");
      tag.className = "dev-status " + status;
      tag.textContent = STATUS_TEXT[status];

      var detail = document.createElement("span");
      detail.className = "dev-detail";
      detail.textContent = clampText(device.detail, 60);

      item.appendChild(kind);
      item.appendChild(name);
      item.appendChild(tag);
      if (detail.textContent) {
        item.appendChild(detail);
      }
      host.appendChild(item);
    });
  }

  /* ---------------- 服务状态 ---------------- */
  function renderBackendTag(ok, text) {
    var tag = $("backend-tag");
    if (!tag) {
      return;
    }
    tag.className = "state-tag " + (ok ? "ok" : "err");
    tag.textContent = clampText(text, 16) || (ok ? "在线" : "离线");

    var dot = $("link-dot");
    if (dot) {
      dot.className = "dot " + (ok ? "ok" : "err");
    }
  }

  /* ---------------- 结果区 ---------------- */
  function clearResult() {
    var box = $("result");
    if (!box) {
      return;
    }
    while (box.firstChild) {
      box.removeChild(box.firstChild);
    }
    box.className = "result";
  }

  function showMessage(text, kind) {
    var box = $("result");
    if (!box) {
      return;
    }
    clearResult();
    var line = document.createElement("p");
    line.className = "result-empty";
    line.textContent = clampText(text, 200);
    box.appendChild(line);
    if (kind) {
      box.className = "result " + kind;
    }
  }

  var FIELDS = [
    ["编号", "code"],
    ["名称", "name"],
    ["状态", "status"],
    ["窗口", "location"],
    ["更新时间", "updated"]
  ];

  function showRecord(record) {
    var box = $("result");
    if (!box || !record || typeof record !== "object") {
      showMessage("未获取到记录内容", "err");
      return;
    }
    clearResult();
    box.className = "result ok";

    var list = document.createElement("dl");
    FIELDS.forEach(function (pair) {
      var value = record[pair[1]];
      if (value === undefined || value === null || value === "") {
        return;
      }
      var dt = document.createElement("dt");
      dt.textContent = pair[0];
      var dd = document.createElement("dd");
      dd.textContent = clampText(value, 60);
      list.appendChild(dt);
      list.appendChild(dd);
    });
    box.appendChild(list);
  }

  /* ---------------- 查询 ---------------- */
  function setBusy(busy) {
    var button = $("btn-lookup");
    if (button) {
      button.disabled = Boolean(busy);
      button.textContent = busy ? "查询中…" : "查询";
    }
    if (pendingTimer) {
      window.clearTimeout(pendingTimer);
      pendingTimer = null;
    }
    if (busy) {
      pendingTimer = window.setTimeout(function () {
        pendingTimer = null;
        setBusy(false);
        showMessage("服务响应超时，请重试或联系现场工作人员", "err");
      }, LOOKUP_TIMEOUT);
    }
  }

  function submitLookup() {
    var input = $("code-input");
    if (!input) {
      return;
    }
    var code = clampText(input.value, 32).trim().toUpperCase();
    if (!code) {
      showMessage("请输入受理编号", "err");
      return;
    }
    if (!/^[A-Z0-9\-]{1,32}$/.test(code)) {
      showMessage("编号只能包含字母、数字与连字符", "err");
      return;
    }
    setBusy(true);
    showMessage("正在查询…");
    if (!send("lookup", { code: code })) {
      setBusy(false);
      showMessage("本地服务通道未就绪，请联系现场工作人员", "err");
    }
  }

  /* ---------------- 屏幕键盘 ---------------- */
  var KEY_ROWS = [
    ["1", "2", "3", "4", "5", "6", "7", "8", "9", "0"],
    ["q", "w", "e", "r", "t", "y", "u", "i", "o", "p"],
    ["a", "s", "d", "f", "g", "h", "j", "k", "l"],
    ["z", "x", "c", "v", "b", "n", "m"]
  ];

  /* 离线拼音表：音节 -> 常用汉字（按使用频率排序，取前若干）。
     不依赖系统输入法（fcitx/ibus），pre-login 环境也能用；
     多音字会在多个音节下重复出现，属正常。 */
  var PY_TABLE = {
    a: "啊阿吖嗄", ai: "爱哀矮挨碍艾唉癌蔼隘", an: "安按暗岸案俺鞍氨庵", ang: "昂盎肮", ao: "奥傲熬澳凹敖袄懊",
    ba: "吧把八爸巴拔罢霸疤靶", bai: "白百摆败拜柏掰", ban: "办半班版般板伴搬斑扮拌", bang: "帮棒榜绑膀邦傍磅",
    bao: "报保包宝抱暴薄饱胞堡褒雹", bei: "被北备背倍贝悲杯碑辈惫", ben: "本笨奔苯", beng: "崩绷泵蹦甭",
    bi: "比笔必闭毕币避鼻壁彼碧臂鄙蔽弊", bian: "变边便编遍辩辨扁鞭贬", biao: "表标彪膘镖", bie: "别憋鳖瘪",
    bin: "宾滨彬斌濒", bing: "并病兵冰饼丙柄秉", bo: "波播博伯拨玻剥菠脖勃搏", bu: "不步部布补捕怖卜哺",
    cai: "才菜采彩财踩材猜裁", can: "参残餐惨灿惭", cang: "仓藏苍舱沧", cao: "草操曹槽糙",
    ce: "测策侧册厕", ceng: "层曾蹭", cha: "查茶差插察叉刹岔诧", chai: "拆柴豺", chan: "产禅缠铲颤馋",
    chang: "长常场厂唱尝肠畅倡偿", chao: "超朝潮炒抄巢吵", che: "车彻撤扯澈", chen: "陈沉晨臣尘衬趁辰",
    cheng: "成城程承称乘诚撑橙秤", chi: "吃持尺迟池齿翅耻斥赤驰", chong: "冲重充虫崇宠", chou: "抽愁丑臭仇绸酬筹",
    chu: "出处初除楚础触储厨锄", chuang: "床创窗闯疮", chui: "吹垂炊锤", chun: "春纯唇淳蠢",
    ci: "次此词刺磁辞慈瓷雌", cong: "从丛聪葱匆", cu: "粗促醋簇", cun: "存村寸蹲", cuo: "错措搓挫",
    da: "大打达答搭瘩", dai: "带代待袋戴贷呆歹怠", dan: "但单担蛋淡胆丹弹旦", dang: "当党档挡荡",
    dao: "到道倒岛刀导盗稻悼", de: "的地得德", deng: "等灯登瞪凳", di: "第地底低敌弟递滴迪抵帝缔笛堤",
    dian: "点电店典垫殿淀惦掂", diao: "掉调吊钓雕刁", die: "跌爹叠蝶碟谍", ding: "定顶订丁盯钉鼎",
    dong: "动东懂冬洞冻栋董", dou: "都斗豆抖陡逗", du: "读度独督毒堵肚渡赌杜镀", duan: "短段断缎锻",
    dui: "对队兑堆", dun: "顿吨蹲盾墩钝", duo: "多朵夺躲舵堕惰", dia: "嗲",
    e: "额恶饿俄鹅娥扼遏", ei: "诶", en: "恩嗯", eng: "嗯", er: "而二儿尔耳饵",
    fa: "发法罚乏伐筏", fan: "反饭犯范翻凡烦返繁泛贩", fang: "方放房防访仿纺芳", fei: "非飞费肥废菲匪肺沸",
    fen: "分份粉奋芬纷坟愤氛", feng: "风封丰峰疯锋逢缝讽奉", fo: "佛", fou: "否",
    fu: "服务夫付副复富父负福府符扶浮幅辅腐赴赋肤",
    gai: "改该盖概丐钙", gan: "干感赶敢甘肝杆秆", gang: "刚钢港岗纲缸杠", gao: "高告搞稿糕膏",
    ge: "个各格歌哥隔革割阁搁戈葛", gei: "给", gen: "跟根", geng: "更耕埂庚",
    gong: "工公共功攻供宫恭拱贡", gou: "够构狗沟购钩勾苟", gu: "故古顾股骨鼓固谷估姑孤雇", gua: "挂瓜刮寡卦",
    guai: "怪乖拐", guan: "关管观官馆惯冠罐灌贯", guang: "光广逛", gui: "规贵归鬼柜桂轨跪瑰",
    gun: "滚棍", guo: "国过果锅裹郭",
    ha: "哈蛤", hai: "还海害孩亥骇", han: "汉含寒喊汗函韩憾", hang: "行航杭巷",
    hao: "好号毫豪耗浩嚎", he: "和合何河喝核盒荷贺赫禾", hei: "黑嘿", hen: "很恨狠痕", heng: "横恒衡哼",
    hong: "红宏洪虹轰哄鸿", hou: "后候厚猴吼喉侯", hu: "户湖呼胡互护虎壶糊忽狐弧", hua: "话化花划华画滑哗",
    huai: "坏怀淮槐", huan: "换还环欢缓唤焕患幻", huang: "黄皇慌荒煌晃谎", hui: "会回挥灰汇惠辉毁悔绘慧",
    hun: "混婚昏魂荤", huo: "活或火获货伙豁祸",
    ji: "机及几级记计基急集即己既技季济鸡积迹击饥疾籍忌剂祭绩极辑",
    jia: "家加价假甲架佳夹嘉贾嫁稼", jian: "见件间建简检减坚尖肩艰监剪剑渐键箭荐贱践舰鉴",
    jiang: "将讲江降奖匠酱浆疆", jiao: "叫教交脚角较焦骄胶郊娇搅",
    jie: "接解结街界节姐借戒届皆竭洁截", jin: "进金今近仅紧尽劲禁浸锦津",
    jing: "经京精景境静竟惊晶睛井警颈竞净镜", jiu: "就九旧酒久救究纠揪",
    ju: "局举据居句具剧巨拒俱惧聚菊矩", juan: "卷捐娟倦眷", jue: "觉决绝掘倔爵", jun: "军均君俊峻菌",
    kai: "开凯慨楷", kan: "看刊砍堪勘坎", kang: "康抗扛炕亢", kao: "靠考烤拷",
    ke: "可科克课客刻颗壳渴咳棵", ken: "肯恳啃垦", kong: "空孔控恐", kou: "口扣叩抠",
    ku: "苦库哭裤酷枯窟", kua: "跨夸垮挎", kuai: "快块筷会", kuan: "宽款", kuang: "况矿狂框筐旷",
    kui: "亏愧溃馈魁", kun: "困昆坤捆", kuo: "扩阔括",
    la: "拉啦辣喇蜡腊垃", lai: "来赖莱", lan: "蓝兰烂懒拦栏篮览缆", lang: "浪朗狼郎廊", lao: "老劳牢捞涝姥",
    le: "了乐勒", lei: "类累泪雷垒蕾磊", leng: "冷愣棱",
    li: "里理力立利李历例离礼丽粒厉励璃梨犁隶哩", lia: "俩", lian: "连联脸练恋莲怜链廉炼",
    liang: "两量亮良凉粮梁晾谅", liao: "了料聊疗辽撩", lie: "列烈裂猎劣", lin: "林临邻淋琳磷鳞",
    ling: "领另零灵令铃玲岭凌陵", liu: "六流留刘柳溜琉榴", long: "龙隆笼拢聋", lou: "楼漏搂陋",
    lu: "路录露陆鲁炉芦卢辱", lv: "绿率旅律虑滤屡缕履", luan: "乱卵", lue: "略掠", lun: "论轮伦沦",
    luo: "落罗络骆萝逻裸",
    ma: "吗妈马码麻骂嘛蚂", mai: "买卖麦迈埋脉", man: "满慢曼漫瞒馒蛮", mang: "忙盲茫芒莽", mao: "毛帽猫贸矛茂冒貌",
    me: "么", mei: "没美每妹媒煤霉梅眉魅", men: "门们闷", meng: "梦蒙猛盟萌孟", mi: "米密迷秘觅蜜眯谜",
    mian: "面免棉眠勉绵", miao: "秒苗描妙瞄", mie: "灭蔑", min: "民敏闽皿悯", ming: "名明命鸣铭",
    mo: "末模莫默摸磨膜抹魔墨陌", mou: "某谋眸", mu: "目木母亩幕慕牧墓募暮",
    na: "那拿哪纳娜钠", nai: "奶耐乃奈", nan: "南难男楠", nao: "脑闹恼挠", ne: "呢", nei: "内馁",
    neng: "能", ni: "你尼泥拟逆腻匿溺妮霓倪昵", nian: "年念粘碾", niang: "娘酿", niao: "鸟尿", nie: "捏镍聂",
    nin: "您", ning: "宁凝拧柠", niu: "牛扭纽钮", nong: "农弄浓脓", nu: "努怒奴", nv: "女",
    nuan: "暖", nuo: "诺挪懦", ou: "欧偶呕殴鸥",
    pa: "怕爬趴帕", pai: "排派拍牌徘", pan: "判盘盼攀畔叛", pang: "旁胖庞磅", pao: "跑炮泡抛袍",
    pei: "配培赔佩陪沛", pen: "盆喷", peng: "朋碰鹏棚蓬膨烹", pi: "皮批疲匹披脾霹屁僻", pian: "片偏篇骗翩",
    piao: "票飘漂瓢", pin: "品频拼贫聘", ping: "平评瓶凭苹屏乒", po: "破迫坡泼颇婆魄", pu: "普铺扑朴葡浦瀑",
    qi: "起其气七期器齐企奇启妻弃旗棋漆岂乞", qia: "恰掐洽", qian: "前钱千签浅牵迁铅谦潜欠歉嵌",
    qiang: "强墙抢腔枪呛", qiao: "桥巧悄敲瞧翘撬", qie: "切且窃茄", qin: "亲勤琴侵秦芹禽",
    qing: "情清请青轻庆倾晴氢顷", qiong: "穷琼", qiu: "求球秋囚丘", qu: "去区取曲趣驱渠屈娶",
    quan: "全权劝圈泉拳犬", que: "却确缺雀鹊", qun: "群裙",
    ran: "然染燃冉", rang: "让嚷壤", rao: "绕扰饶", re: "热惹", ren: "人认任仁忍刃韧",
    reng: "仍扔", ri: "日", rong: "容荣融绒熔", rou: "肉柔揉", ru: "如入乳辱儒汝",
    ruan: "软阮", rui: "瑞锐睿", ruo: "若弱",
    sa: "撒洒萨", sai: "赛塞腮", san: "三散伞叁", sang: "桑嗓丧", sao: "扫嫂骚", se: "色涩瑟",
    sen: "森", sha: "沙杀啥纱傻砂", shai: "晒筛", shan: "山善闪衫扇珊删陕", shang: "上商伤尚赏晌",
    shao: "少烧稍勺绍哨梢", she: "设社舍蛇射摄涉奢", shei: "谁",
    shen: "什身深神甚审伸申肾渗慎", sheng: "生声省胜升圣盛剩绳牲",
    shi: "是时事实使市师十识食史示式室试势适诗释湿尸拾矢驶饰",
    shou: "手受收首守售授瘦寿", shu: "书数术树属束输熟署舒蔬殊竖鼠述",
    shua: "刷耍", shuai: "帅摔甩", shuan: "栓拴涮", shuang: "双爽霜", shui: "水谁睡税", shun: "顺瞬",
    shuo: "说硕烁", si: "四思死司私丝斯撕寺肆饲", song: "送松宋颂诵", sou: "搜艘", su: "速素苏诉俗塑肃",
    suan: "算酸蒜", sui: "虽随岁碎遂髓穗", sun: "损孙笋", suo: "所索锁缩嗦",
    ta: "他她它塔踏塌", tai: "太台态抬胎泰", tan: "谈探弹坦叹摊贪滩", tang: "堂唐糖躺烫汤塘",
    tao: "套讨逃桃淘陶", te: "特", teng: "疼腾藤", ti: "体题提替梯踢剃啼", tian: "天田填甜添舔",
    tiao: "条跳挑调", tie: "铁贴帖", ting: "听停庭挺厅亭", tong: "同通统痛童铜桶筒",
    tou: "头投透偷", tu: "图土突途吐兔徒涂", tuan: "团", tui: "推退腿褪", tun: "吞屯",
    tuo: "脱托拖妥驼拓",
    wa: "挖娃瓦袜蛙", wai: "外歪", wan: "完万晚玩碗湾弯挽顽", wang: "王往网望忘亡汪旺",
    wei: "为位未委卫围危味微伟威喂胃慰尾", wen: "问文稳温闻纹吻", weng: "翁嗡", wo: "我握卧窝蜗",
    wu: "无五物务午武屋误舞雾污吴悟",
    xi: "西系洗细喜席习息吸希稀戏溪析悉膝惜", xia: "下夏吓峡虾狭霞",
    xian: "先现线县显险鲜限闲献陷仙掀羡", xiang: "想向相象项香乡响箱详享",
    xiao: "小笑校消效销晓孝肖削宵", xie: "写些谢鞋协斜携泄械屑歇",
    xin: "新心信辛欣薪芯", xing: "行性形星姓兴幸醒刑型", xiong: "兄雄胸凶熊", xiu: "修秀休羞锈袖",
    xu: "需许须续序虚徐旭蓄绪", xuan: "选宣旋悬玄喧", xue: "学雪血穴", xun: "讯训寻巡迅询循",
    ya: "呀压牙亚雅押鸭哑", yan: "眼研严烟言沿盐演验延颜炎厌宴艳", yang: "样阳养洋羊氧仰痒",
    yao: "要药摇咬腰邀遥妖耀", ye: "也业夜叶爷野页液",
    yi: "一以已意义议医易衣移依乙亿忆艺亦译异益谊", yin: "因引音印银阴饮隐姻",
    ying: "应英影营迎硬赢映鹰婴", yong: "用永勇拥涌佣庸",
    you: "有又由右油友游优邮犹诱幼", yu: "于与语育遇鱼雨预余玉予域欲渔愉愚",
    yuan: "元原员院远愿园圆源缘怨", yue: "月约越阅跃悦岳", yun: "运云允匀韵孕",
    za: "杂砸咋", zai: "在再载灾栽宰", zan: "咱赞暂攒", zang: "脏葬赃", zao: "早造遭糟澡燥枣",
    ze: "则责择泽", zei: "贼", zen: "怎", zeng: "增赠憎", zha: "扎炸眨渣闸",
    zhai: "摘窄债宅", zhan: "站占展战粘沾盏斩", zhang: "张长章掌涨帐胀障丈", zhao: "找照招赵召兆罩",
    zhe: "这着者折哲遮浙", zhei: "这", zhen: "真镇针阵振珍诊震侦",
    zheng: "正政整证争征挣睁蒸症郑", zhi: "之只知直制指质治志支枝织职致置止纸智执",
    zhong: "中种重众终忠钟肿仲", zhou: "周州洲轴舟粥皱昼",
    zhu: "主住注助著竹驻猪珠株筑祝逐烛", zhua: "抓爪", zhuan: "转专砖赚", zhuang: "装状庄撞壮妆",
    zhui: "追坠缀锥", zhun: "准", zhuo: "桌捉卓琢",
    zi: "自子字资紫姿滋仔籽", zong: "总宗综踪纵棕", zou: "走奏揍", zu: "组族足阻租卒祖", zuan: "钻纂",
    zui: "最罪嘴醉", zun: "尊遵", zuo: "作做左坐座昨佐"
  };

  /* 拼音词表：整词候选（排在单字前面）。键是连续拼音，值是对应词。 */
  var PY_WORDS = {
    chaxun: "查询", shouli: "受理", bianhao: "编号", chuangkou: "窗口",
    lingqu: "领取", banli: "办理", dengdai: "等待", yiwu: "业务",
    fuwu: "服务", yanzheng: "验证", dabao: "打包", wancheng: "完成",
    nihao: "你好", xiexie: "谢谢", zaijian: "再见", qingwen: "请问",
    duibuqi: "对不起", meiguanxi: "没关系", shenfenzheng: "身份证",
    shoujihao: "手机号", yishouli: "已受理", daiqingqu: "待领取",
    qingchongxin: "请重新", shibai: "失败", chenggong: "成功",
    zhongwen: "中文", shurufa: "输入法", jianpan: "键盘", shouxie: "手写",
    xitong: "系统", guanli: "管理", tuichu: "退出", bangzhu: "帮助"
  };

  /* 拼音缓冲为空时的常用字直选 */
  var PY_COMMON = "的一是在不了有和人这中大为上个国我以要他时来用们生到作地于出就分对成会可主发年动同工也能下过子说产种面而方后多定行学法所民得经十三之进着等部度家电力里如水高化二理起小物现实加量都两体制机当使点从业本去把性好应开它合还因由其些然前外天政四日那社义事平形相全表间样与关各重并直军队很情最明看原又么利比或但质气第向道命此变条只结解问意建月公无系";

  var activeInput = null;
  var shiftOn = false;
  var kbMode = "en";            // en | pinyin | handwrite
  var pyBuffer = "";            // 拼音模式下输入的字母，未上屏

  /* ---------------- 模式切换 ---------------- */
  function switchKbMode(mode) {
    if (mode !== "en" && mode !== "pinyin" && mode !== "handwrite") {
      return;
    }
    kbMode = mode;
    pyBuffer = "";

    var grid = $("kb-grid");
    var cand = $("kb-candidates");
    var hw = $("kb-handwrite");

    if (mode === "handwrite") {
      grid.hidden = true;
      if (cand) cand.hidden = true;
      hw.hidden = false;
      if (!hwInit) {
        initHandwrite();
      }
      // 预热字模库（分片渲染，避免切换时卡顿）
      setTimeout(function () { hwBuildTemplates(60); }, 0);
    } else {
      grid.hidden = false;
      if (hw) hw.hidden = true;
      if (cand) {
        cand.hidden = mode !== "pinyin";
        if (mode === "pinyin") {
          renderPinyinCandidates();
        }
      }
    }

    // 高亮当前模式按钮
    var buttons = document.querySelectorAll("[data-mode]");
    for (var i = 0; i < buttons.length; i += 1) {
      if (buttons[i].getAttribute("data-mode") === mode) {
        buttons[i].classList.add("active");
      } else {
        buttons[i].classList.remove("active");
      }
    }
  }

  /* ---------------- 拼音匹配 ---------------- */
  function pyPush(chars, out, seen) {
    for (var i = 0; i < chars.length; i += 1) {
      var c = chars.charAt(i);
      if (!seen[c]) {
        seen[c] = 1;
        out.push(c);
      }
    }
  }

  /* 整词候选：拼音以当前输入开头的词，短词优先（"ni" -> 你好） */
  function pyWords(buf, out) {
    var list = [];
    var py;
    for (py in PY_WORDS) {
      if (PY_WORDS.hasOwnProperty(py) && py.indexOf(buf) === 0) {
        list.push(py);
      }
    }
    list.sort(function (a, b) { return a.length - b.length; });
    for (var i = 0; i < list.length; i += 1) {
      out.push(PY_WORDS[list[i]]);
    }
  }

  /* 返回候选字数组；buf 为空时给常用字。
     支持前缀匹配（n -> 你年那…），也支持整串连打（nihao -> 你好 / 好）。 */
  function pyCandidates(buf) {
    var out = [];
    var seen = {};
    var syl;
    var text = String(buf || "").toLowerCase();

    if (!text) {
      pyPush(PY_COMMON, out, seen);
      return out;
    }

    // 两个字母以上才给整词候选，避免一个字母就刷出一堆词
    if (text.length >= 2) {
      pyWords(text, out);
    }

    for (syl in PY_TABLE) {
      if (PY_TABLE.hasOwnProperty(syl) && syl.indexOf(text) === 0) {
        pyPush(PY_TABLE[syl], out, seen);
      }
    }
    if (out.length) {
      return out;
    }

    // 整串匹配不上：按最长音节切分，剩余部分继续做前缀匹配
    var rest = text;
    while (rest.length > 1) {
      var cut = 0;
      for (var n = Math.min(6, rest.length); n >= 1; n -= 1) {
        if (PY_TABLE[rest.slice(0, n)]) {
          cut = n;
          break;
        }
      }
      if (!cut) {
        break;
      }
      rest = rest.slice(cut);
    }
    if (rest && rest !== text) {
      for (syl in PY_TABLE) {
        if (PY_TABLE.hasOwnProperty(syl) && syl.indexOf(rest) === 0) {
          pyPush(PY_TABLE[syl], out, seen);
        }
      }
    }
    return out;
  }

  function renderPinyinCandidates() {
    var host = $("kb-candidates");
    if (!host) {
      return;
    }
    while (host.firstChild) {
      host.removeChild(host.firstChild);
    }
    var tip = document.createElement("span");
    tip.className = "cand-tip";
    tip.textContent = pyBuffer ? "拼音：" + pyBuffer : "常用字：";
    host.appendChild(tip);

    var list = pyCandidates(pyBuffer);
    if (!list.length) {
      var none = document.createElement("span");
      none.className = "cand-tip";
      none.textContent = "无匹配，按“退格”修改";
      host.appendChild(none);
      return;
    }
    var limit = Math.min(list.length, 60);
    for (var i = 0; i < limit; i += 1) {
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "cand-char";
      btn.setAttribute("data-char", list[i]);
      btn.textContent = list[i];
      host.appendChild(btn);
    }
  }

  /* 选第一个候选上屏（空格/回车用） */
  function commitPinyin() {
    var list = pyCandidates(pyBuffer);
    if (!list.length) {
      return false;
    }
    insertText(list[0]);
    pyBuffer = "";
    renderPinyinCandidates();
    return true;
  }

  function insertText(text) {
    if (!activeInput) {
      return;
    }
    // 退出 PIN 只接受数字；屏幕键盘上的字母/空格直接忽略。
    if (activeInput.id === "exit-pin" && !/^\d+$/.test(text)) {
      return;
    }
    var value = activeInput.value || "";
    var start = activeInput.selectionStart;
    var end = activeInput.selectionEnd;
    if (typeof start !== "number" || typeof end !== "number") {
      start = value.length;
      end = value.length;
    }
    var next = value.slice(0, start) + text + value.slice(end);
    var max = activeInput.maxLength > 0 ? activeInput.maxLength : 999;
    if (next.length > max) {
      next = next.slice(0, max);
    }
    activeInput.value = next;
    var caret = Math.min(start + text.length, next.length);
    try {
      activeInput.setSelectionRange(caret, caret);
    } catch (err) {
      /* 某些 WebKit 版本对 type=text 也允许，失败则忽略 */
    }
    updateKbTarget();
  }

  function backspace() {
    if (!activeInput) {
      return;
    }
    var value = activeInput.value || "";
    var start = activeInput.selectionStart;
    var end = activeInput.selectionEnd;
    if (typeof start !== "number" || typeof end !== "number") {
      start = value.length;
      end = value.length;
    }
    if (start === end && start > 0) {
      start -= 1;
    }
    activeInput.value = value.slice(0, start) + value.slice(end);
    try {
      activeInput.setSelectionRange(start, start);
    } catch (err) {
      /* ignore */
    }
    updateKbTarget();
  }

  function updateKbTarget() {
    var label = $("kb-target");
    if (!label) {
      return;
    }
    // 退出 PIN 绝不在键盘标题里回显明文。
    if (activeInput && activeInput.id === "exit-pin") {
      label.textContent = "输入：退出 PIN";
      return;
    }
    var text = activeInput ? (activeInput.value || "") : "";
    label.textContent = text ? "输入：" + clampText(text, 24) : "输入";
  }

  function buildKeyboard() {
    var grid = $("kb-grid");
    if (!grid) {
      return;
    }
    KEY_ROWS.forEach(function (row) {
      row.forEach(function (key) {
        var button = document.createElement("button");
        button.type = "button";
        button.className = "key";
        button.setAttribute("data-key", key);
        button.textContent = shiftOn ? key.toUpperCase() : key;
        grid.appendChild(button);
      });
      // 每行补齐到 10 列，保持网格整齐
      for (var i = row.length; i < 10; i += 1) {
        var spacer = document.createElement("span");
        spacer.className = "key-spacer";
        grid.appendChild(spacer);
      }
    });

    var funcs = [
      ["shift", "大写", "key-func"],
      ["space", "空格", "key-wide"],
      ["back", "退格", "key-func"],
      ["enter", "回车", "key-func"]
    ];
    funcs.forEach(function (item) {
      var button = document.createElement("button");
      button.type = "button";
      button.className = "key " + item[2];
      button.setAttribute("data-action", item[0]);
      button.textContent = item[1];
      grid.appendChild(button);
    });
  }

  function showKeyboard(show) {
    var panel = $("keyboard");
    if (panel) {
      panel.hidden = !show;
    }
    if (show) {
      updateKbTarget();
    }
  }

  function onKeyClick(event) {
    var target = event.target;
    if (!target || target.tagName !== "BUTTON") {
      return;
    }

    // -------- 顶部模式切换 --------
    var mode = target.getAttribute("data-mode");
    if (mode) {
      switchKbMode(mode);
      return;
    }

    // -------- 中文候选字（拼音候选 / 手写候选） --------
    var ch = target.getAttribute("data-char");
    if (ch) {
      insertText(ch);
      if (kbMode === "pinyin") {
        pyBuffer = "";
        renderPinyinCandidates();
      } else if (kbMode === "handwrite") {
        // 选完字就清板，避免重复输入
        clearHandwrite();
      }
      return;
    }

    // -------- 手写板操作 --------
    var action = target.getAttribute("data-action");
    if (action === "hw-clear") {
      clearHandwrite();
      return;
    }
    if (action === "hw-submit") {
      submitHandwrite();
      return;
    }

    var key = target.getAttribute("data-key");

    if (key) {
      // 拼音模式：字母先进入拼音缓冲，选候选字后才上屏
      if (kbMode === "pinyin" && /^[a-z]$/i.test(key)) {
        if (pyBuffer.length < 24) {
          pyBuffer += key.toLowerCase();
          renderPinyinCandidates();
        }
        return;
      }
      insertText(shiftOn && /[a-z]/.test(key) ? key.toUpperCase() : key);
      return;
    }
    if (action === "space") {
      if (kbMode === "pinyin" && pyBuffer) {
        commitPinyin();
        return;
      }
      insertText(" ");
    } else if (action === "back") {
      if (kbMode === "pinyin" && pyBuffer) {
        pyBuffer = pyBuffer.slice(0, -1);
        renderPinyinCandidates();
        return;
      }
      backspace();
    } else if (action === "enter") {
      if (kbMode === "pinyin" && pyBuffer && commitPinyin()) {
        return;
      }
      if (activeInput && activeInput.id === "exit-pin") {
        submitExitPin();
      } else {
        submitLookup();
        showKeyboard(false);
      }
    } else if (action === "shift") {
      shiftOn = !shiftOn;
      refreshKeyLabels();
    } else if (action === "clear") {
      pyBuffer = "";
      if (kbMode === "pinyin") {
        renderPinyinCandidates();
      }
      if (activeInput) {
        activeInput.value = "";
        updateKbTarget();
      }
      if (activeInput && activeInput.id === "exit-pin") {
        setText($("exit-msg"), "");
      } else {
        clearResult();
      }
    } else if (action === "hide") {
      showKeyboard(false);
      send("hideKeyboard", {});
    }
  }

  function refreshKeyLabels() {
    var grid = $("kb-grid");
    if (!grid) {
      return;
    }
    var keys = grid.querySelectorAll("[data-key]");
    for (var i = 0; i < keys.length; i += 1) {
      var raw = keys[i].getAttribute("data-key") || "";
      keys[i].textContent = shiftOn && /[a-z]/.test(raw) ? raw.toUpperCase() : raw;
    }
  }

  /* ---------------- 手写模式 ---------------- */
  var hwInit = false;
  var hwCanvas = null;
  var hwCtx = null;
  var hwStrokes = [];
  var hwCurrent = null;
  var hwDrawing = false;

  function initHandwrite() {
    hwInit = true;
    hwCanvas = $("hw-canvas");
    if (!hwCanvas) {
      return;
    }
    hwCtx = hwCanvas.getContext("2d");
    hwCtx.lineCap = "round";
    hwCtx.lineJoin = "round";
    hwCtx.strokeStyle = "#111";
    hwCtx.lineWidth = 6;
    clearHandwrite();

    // 指针事件（兼容触屏与鼠标）
    hwCanvas.addEventListener("pointerdown", function (e) {
      hwDrawing = true;
      hwCurrent = [];
      hwCanvas.setPointerCapture(e.pointerId);
      var pos = _hwPos(e);
      hwCurrent.push(pos);
      hwCtx.beginPath();
      hwCtx.moveTo(pos.x, pos.y);
      e.preventDefault();
    });
    hwCanvas.addEventListener("pointermove", function (e) {
      if (!hwDrawing) return;
      var pos = _hwPos(e);
      hwCurrent.push(pos);
      hwCtx.lineTo(pos.x, pos.y);
      hwCtx.stroke();
      e.preventDefault();
    });
    hwCanvas.addEventListener("pointerup", _hwEnd);
    hwCanvas.addEventListener("pointercancel", _hwEnd);
    hwCanvas.addEventListener("pointerleave", _hwEnd);
  }

  function _hwPos(e) {
    var rect = hwCanvas.getBoundingClientRect();
    var scaleX = hwCanvas.width / rect.width;
    var scaleY = hwCanvas.height / rect.height;
    return { x: (e.clientX - rect.left) * scaleX, y: (e.clientY - rect.top) * scaleY };
  }

  function _hwEnd(e) {
    if (!hwDrawing) return;
    hwDrawing = false;
    if (hwCurrent && hwCurrent.length > 0) {
      hwStrokes.push(hwCurrent);
    }
    hwCurrent = null;
    if (e && hwCanvas && hwCanvas.hasPointerCapture && hwCanvas.hasPointerCapture(e.pointerId)) {
      hwCanvas.releasePointerCapture(e.pointerId);
    }
  }

  function clearHandwrite() {
    hwStrokes = [];
    hwCurrent = null;
    hwDrawing = false;
    if (hwCanvas && hwCtx) {
      hwCtx.fillStyle = "#ffffff";
      hwCtx.fillRect(0, 0, hwCanvas.width, hwCanvas.height);
      hwCtx.strokeStyle = "#111";
      hwCtx.lineWidth = 6;
    }
    hwHideCandidates();
  }

  /* ---------------- 离线手写识别（字模匹配） ----------------
     不再依赖外部 OCR 引擎：把用户笔迹与候选字渲染出的字形都归一化成 48×48
     位图，用倒角距离（chamfer）互相比对，取最像的前若干个字作为候选。
     零依赖、完全离线；单字识别，形近字由用户从候选里挑。 */
  var HW_SIZE = 48;       // 归一化位图边长
  var HW_PAD = 4;         // 位图四周留白
  var HW_TARGET = 12;     // 返回候选个数
  var HW_GLYPH = 120;     // 字模渲染画布边长
  var HW_FONT = 'bold 104px "Noto Sans CJK SC", "Source Han Sans SC", "Microsoft YaHei", sans-serif';
  var hwTpl = null;       // 已构建的字模（分片追加）
  var hwTplJob = null;    // 字模分片构建任务状态

  function _hwCanvas(size) {
    var c = document.createElement("canvas");
    c.width = size;
    c.height = size;
    return c;
  }

  /* 找画布内非白像素的包围盒 */
  function _hwBox(canvas, x, y, w, h) {
    var data;
    try {
      data = canvas.getContext("2d").getImageData(x, y, w, h).data;
    } catch (err) {
      return null;
    }
    var minX = w, minY = h, maxX = -1, maxY = -1;
    for (var row = 0; row < h; row += 1) {
      for (var col = 0; col < w; col += 1) {
        var p = (row * w + col) * 4;
        if (data[p] < 170 || data[p + 1] < 170 || data[p + 2] < 170) {
          if (col < minX) { minX = col; }
          if (col > maxX) { maxX = col; }
          if (row < minY) { minY = row; }
          if (row > maxY) { maxY = row; }
        }
      }
    }
    if (maxX < 0) {
      return null;
    }
    return { x: x + minX, y: y + minY, w: maxX - minX + 1, h: maxY - minY + 1 };
  }

  /* 按包围盒等比缩放居中到 48×48，再二值化成位图。
     用 2× 超采样取每 2×2 块中最深的像素：大幅缩小时细笔画不会被平均成
     浅灰而"消失"（否则写得越大反而越认不出）。 */
  function _hwBits(canvas, box) {
    var bits = new Uint8Array(HW_SIZE * HW_SIZE);
    if (!box || box.w <= 0 || box.h <= 0) {
      return bits;
    }
    var SS = 2;
    var side = HW_SIZE * SS;
    var inner = side - HW_PAD * SS * 2;
    var scale = inner / Math.max(box.w, box.h);
    var dw = Math.max(1, box.w * scale);
    var dh = Math.max(1, box.h * scale);

    var big = _hwCanvas(side);
    var ctx = big.getContext("2d");
    ctx.fillStyle = "#fff";
    ctx.fillRect(0, 0, side, side);
    ctx.imageSmoothingEnabled = true;
    ctx.drawImage(canvas, box.x, box.y, box.w, box.h,
                  (side - dw) / 2, (side - dh) / 2, dw, dh);

    var data;
    try {
      data = ctx.getImageData(0, 0, side, side).data;
    } catch (err) {
      return bits;
    }
    for (var y = 0; y < HW_SIZE; y += 1) {
      for (var x = 0; x < HW_SIZE; x += 1) {
        var darkest = 255;
        for (var dy = 0; dy < SS; dy += 1) {
          for (var dx = 0; dx < SS; dx += 1) {
            var p = (((y * SS + dy) * side) + (x * SS + dx)) * 4;
            if (data[p] < darkest) {
              darkest = data[p];
            }
          }
        }
        if (darkest < 220) {
          bits[y * HW_SIZE + x] = 1;
        }
      }
    }
    return bits;
  }

  /* 3-4 倒角距离变换：每个像素到最近笔画像素的近似距离 */
  function _hwDistance(bits) {
    var INF = 9999;
    var n = HW_SIZE;
    var dt = new Int16Array(bits.length);
    var i, x, y, idx, v;
    for (i = 0; i < bits.length; i += 1) {
      dt[i] = bits[i] ? 0 : INF;
    }
    for (y = 0; y < n; y += 1) {
      for (x = 0; x < n; x += 1) {
        idx = y * n + x;
        v = dt[idx];
        if (v === 0) { continue; }
        if (y > 0) { v = Math.min(v, dt[idx - n] + 1); }
        if (x > 0) { v = Math.min(v, dt[idx - 1] + 1); }
        if (x > 0 && y > 0) { v = Math.min(v, dt[idx - n - 1] + 2); }
        if (x < n - 1 && y > 0) { v = Math.min(v, dt[idx - n + 1] + 2); }
        dt[idx] = v;
      }
    }
    for (y = n - 1; y >= 0; y -= 1) {
      for (x = n - 1; x >= 0; x -= 1) {
        idx = y * n + x;
        v = dt[idx];
        if (v === 0) { continue; }
        if (y < n - 1) { v = Math.min(v, dt[idx + n] + 1); }
        if (x < n - 1) { v = Math.min(v, dt[idx + 1] + 1); }
        if (x < n - 1 && y < n - 1) { v = Math.min(v, dt[idx + n + 1] + 2); }
        if (x > 0 && y < n - 1) { v = Math.min(v, dt[idx + n - 1] + 2); }
        dt[idx] = v;
      }
    }
    return dt;
  }

  function _hwFeature(bits) {
    var ink = 0;
    for (var i = 0; i < bits.length; i += 1) {
      ink += bits[i];
    }
    return { bits: bits, dt: _hwDistance(bits), ink: ink };
  }

  /* 手写字模候选集：数字 + 字母 + 常用字 + 每个拼音音节的前两个字。
     只用 PY_COMMON（200 字）会漏掉"口""手"这类简单字，导致画了也认不出。 */
  function hwTemplateChars() {
    var chars = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ" + PY_COMMON;
    var syl;
    for (syl in PY_TABLE) {
      if (!PY_TABLE.hasOwnProperty(syl)) {
        continue;
      }
      var list = PY_TABLE[syl];
      var take = Math.min(2, list.length);
      for (var i = 0; i < take; i += 1) {
        chars += list.charAt(i);
      }
    }
    return chars;
  }

  function _hwRenderGlyph(ch, canvas, list, seen) {
    if (seen[ch]) {
      return;
    }
    seen[ch] = 1;
    var ctx = canvas.getContext("2d");
    ctx.fillStyle = "#fff";
    ctx.fillRect(0, 0, HW_GLYPH, HW_GLYPH);
    ctx.fillStyle = "#000";
    ctx.font = HW_FONT;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(ch, HW_GLYPH / 2, HW_GLYPH / 2);
    var box = _hwBox(canvas, 0, 0, HW_GLYPH, HW_GLYPH);
    if (!box) {
      return;
    }
    var feat = _hwFeature(_hwBits(canvas, box));
    if (feat.ink < 4) {
      return;
    }
    list.push({ ch: ch, bits: feat.bits, dt: feat.dt, ink: feat.ink });
  }

  /* 分片构建字模库（每片 60 个）：构建期间已完成的字立即可用于识别，
     不会在切到手写模式时卡住界面。 */
  function hwBuildTemplates(chunk) {
    if (!hwTplJob) {
      hwTplJob = {
        chars: hwTemplateChars(),
        idx: 0,
        list: [],
        seen: {},
        canvas: _hwCanvas(HW_GLYPH)
      };
      hwTpl = hwTplJob.list;
    }
    var job = hwTplJob;
    var end = Math.min(job.idx + (chunk || 60), job.chars.length);
    for (var i = job.idx; i < end; i += 1) {
      _hwRenderGlyph(job.chars.charAt(i), job.canvas, job.list, job.seen);
    }
    job.idx = end;
    if (job.idx < job.chars.length) {
      setTimeout(function () { hwBuildTemplates(chunk); }, 0);
    }
  }

  function hwTemplates() {
    if (!hwTplJob) {
      hwBuildTemplates(100000);   // 兜底：还没开始就一次性建完
    }
    return hwTpl || [];
  }

  /* 双向倒角距离：数值越小越像 */
  function _hwScore(a, b) {
    var i, sum = 0;
    for (i = 0; i < a.bits.length; i += 1) {
      if (a.bits[i]) { sum += b.dt[i]; }
    }
    var s1 = sum / (a.ink || 1);
    sum = 0;
    for (i = 0; i < b.bits.length; i += 1) {
      if (b.bits[i]) { sum += a.dt[i]; }
    }
    var s2 = sum / (b.ink || 1);
    return s1 + s2;
  }

  /* 内置字模兜底：Zinnia 不可用时仍能给出一批候选，返回字（字符串）数组 */
  function hwRecognize() {
    var box = _hwBox(hwCanvas, 0, 0, hwCanvas.width, hwCanvas.height);
    if (!box) {
      return [];
    }
    var feat = _hwFeature(_hwBits(hwCanvas, box));
    if (feat.ink < 8) {
      return [];
    }
    var list = hwTemplates();
    var scored = [];
    for (var i = 0; i < list.length; i += 1) {
      scored.push({ ch: list[i].ch, s: _hwScore(feat, list[i]) });
    }
    scored.sort(function (a, b) { return a.s - b.s; });
    var chars = [];
    for (var j = 0; j < Math.min(scored.length, HW_TARGET); j += 1) {
      chars.push(scored[j].ch);
    }
    return chars;
  }

  function hwShowCandidates(chars) {
    var host = $("kb-candidates");
    if (!host || !chars || !chars.length) {
      return;
    }
    while (host.firstChild) {
      host.removeChild(host.firstChild);
    }
    var tip = document.createElement("span");
    tip.className = "cand-tip";
    tip.textContent = "手写候选：";
    host.appendChild(tip);
    for (var i = 0; i < chars.length; i += 1) {
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "cand-char";
      btn.setAttribute("data-char", chars[i]);
      btn.textContent = chars[i];
      host.appendChild(btn);
    }
    host.hidden = false;
  }

  function hwHideCandidates() {
    var host = $("kb-candidates");
    if (host && kbMode === "handwrite") {
      host.hidden = true;
    }
  }

  /* 笔画压缩：每笔最多 64 个点 */
  function hwCompactStrokes() {
    return hwStrokes.map(function (stroke) {
      var out = [];
      var step = Math.max(1, Math.floor(stroke.length / 64));
      for (var i = 0; i < stroke.length; i += step) {
        out.push([Math.round(stroke[i].x), Math.round(stroke[i].y)]);
      }
      return out;
    });
  }

  /* Zinnia 不可用或通道未就绪时的兜底路径 */
  function hwFallback(notice) {
    var chars = hwRecognize();
    if (!chars.length) {
      showMessage(notice || "没认出笔画，请重写一次", "err");
      return;
    }
    hwShowCandidates(chars);
    showMessage("请从下方候选里选择要输入的字");
  }

  function submitHandwrite() {
    if (!hwStrokes.length) {
      showMessage("手写板是空的，请先书写", "err");
      return;
    }
    var payload = {
      strokes: hwCompactStrokes(),
      width: hwCanvas.width,
      height: hwCanvas.height
    };
    if (send("recognizeStroke", payload)) {
      showMessage("正在识别手写…");
      return;
    }
    // 没有本地服务通道（例如浏览器里直接调试）时用内置字模
    hwFallback();
  }

  /* ---------------- 退出 PIN ---------------- */
  function setExitBusy(busy) {
    exitBusy = Boolean(busy);
    var confirm = $("exit-confirm");
    if (confirm) {
      confirm.disabled = exitBusy;
      confirm.textContent = exitBusy ? "校验中…" : "确认退出";
    }
    if (exitTimer) {
      window.clearTimeout(exitTimer);
      exitTimer = null;
    }
    if (exitBusy) {
      exitTimer = window.setTimeout(function () {
        exitTimer = null;
        setExitBusy(false);
        setText($("exit-msg"), "校验超时，请重试");
      }, EXIT_TIMEOUT);
    }
  }

  function showExitPrompt() {
    var gate = $("exit-gate");
    var input = $("exit-pin");
    if (!gate || !input) {
      return;
    }
    if (!gate.hidden) {
      // 已经打开时不重置输入（Esc 重复触发、长按重复触发都走这里）。
      try {
        input.focus();
      } catch (err) {
        /* ignore */
      }
      return;
    }
    gate.hidden = false;
    document.body.classList.add("exit-open");
    setText($("exit-msg"), "");
    input.value = "";
    exitPreviousInput = activeInput;
    activeInput = input;
    try {
      input.focus();
    } catch (err) {
      /* ignore */
    }
    showKeyboard(true);
    send("showKeyboard", {});
    updateKbTarget();
  }

  function hideExitPrompt() {
    var gate = $("exit-gate");
    var input = $("exit-pin");
    if (!gate || gate.hidden) {
      return;
    }
    gate.hidden = true;
    document.body.classList.remove("exit-open");
    setExitBusy(false);
    setText($("exit-msg"), "");
    if (input) {
      input.value = "";
    }
    if (activeInput === input) {
      activeInput = exitPreviousInput || $("code-input");
    }
    exitPreviousInput = null;
    showKeyboard(false);
    send("hideKeyboard", {});
    updateKbTarget();
  }

  function submitExitPin() {
    var gate = $("exit-gate");
    var input = $("exit-pin");
    if (!gate || gate.hidden || !input || exitBusy) {
      return;
    }
    var pin = clampText(input.value, 12).trim();
    if (!/^\d{4,12}$/.test(pin)) {
      setText($("exit-msg"), "请输入 4-12 位数字 PIN");
      return;
    }
    setText($("exit-msg"), "");
    setExitBusy(true);
    if (!send("requestExit", { pin: pin })) {
      setExitBusy(false);
      setText($("exit-msg"), "本地服务通道未就绪");
    }
  }

  /* ---------------- 屏保 ---------------- */
  function mediaSrcOk(src) {
    // 只接受 Python 缓存后的本地文件地址，拒绝远程 URL 与路径穿越
    return typeof src === "string" && src.indexOf("file://") === 0 && src.indexOf("..") < 0;
  }

  function normalizePlaylist(payload) {
    if (!payload || !Array.isArray(payload.items)) {
      return [];
    }
    var out = [];
    payload.items.forEach(function (item) {
      if (!item || typeof item !== "object" || !mediaSrcOk(item.src)) {
        return;
      }
      var type = item.type === "video" ? "video" : (item.type === "image" ? "image" : "");
      if (!type) {
        return;
      }
      out.push({ type: type, src: item.src, caption: clampText(item.caption, 64) });
    });
    return out.slice(0, 60);
  }

  function stopScreenMedia() {
    if (ss.rotateTimer) {
      window.clearTimeout(ss.rotateTimer);
      ss.rotateTimer = null;
    }
    var stage = $("ss-stage");
    var video = stage && stage.querySelector("video");
    if (video) {
      try {
        video.pause();
      } catch (err) {
        /* ignore */
      }
    }
  }

  function scheduleScreenNext(delay) {
    if (ss.rotateTimer) {
      window.clearTimeout(ss.rotateTimer);
    }
    ss.rotateTimer = window.setTimeout(playScreenNext, delay);
  }

  function playScreenNext() {
    if (!ss.active) {
      return;
    }
    var stage = $("ss-stage");
    if (!stage) {
      return;
    }
    stopScreenMedia();
    while (stage.firstChild) {
      stage.removeChild(stage.firstChild);
    }
    setText($("ss-caption"), "");

    if (!ss.items.length) {
      // 没有后端素材时显示内置动效屏保
      scheduleScreenNext(12000);
      return;
    }

    var item = ss.items[ss.index % ss.items.length];
    ss.index += 1;

    if (item.type === "video") {
      var video = document.createElement("video");
      video.className = "ss-media";
      video.src = item.src;
      video.muted = true;
      video.autoplay = true;
      video.setAttribute("playsinline", "");
      video.addEventListener("ended", playScreenNext);
      video.addEventListener("error", function () {
        scheduleScreenNext(1500);            // 避免坏素材造成瞬时死循环
      });
      stage.appendChild(video);
      var playing = video.play();
      if (playing && typeof playing.catch === "function") {
        playing.catch(function () {
          scheduleScreenNext(4000);
        });
      }
    } else {
      var img = document.createElement("img");
      img.className = "ss-media";
      img.src = item.src;
      img.alt = "";
      img.addEventListener("error", function () {
        scheduleScreenNext(1500);
      });
      stage.appendChild(img);
      scheduleScreenNext(9000);
    }
    setText($("ss-caption"), item.caption || "");
  }

  function showScreensaver() {
    if (!ss.enabled || ss.active) {
      return;
    }
    var gate = $("exit-gate");
    if (gate && !gate.hidden) {
      return;                       // 管理员正在输入 PIN，不打断
    }
    var upgrade = $("upgrade");
    if (upgrade && !upgrade.hidden) {
      return;                       // 升级过程中不显示屏保
    }
    ss.active = true;
    var overlay = $("screensaver");
    if (overlay) {
      overlay.hidden = false;
    }
    playScreenNext();
  }

  function hideScreensaver() {
    if (!ss.active) {
      return;
    }
    ss.active = false;
    stopScreenMedia();
    var overlay = $("screensaver");
    if (overlay) {
      overlay.hidden = true;
    }
    var stage = $("ss-stage");
    if (stage) {
      while (stage.firstChild) {
        stage.removeChild(stage.firstChild);
      }
    }
  }

  function scheduleScreensaver() {
    if (!ss.enabled) {
      return;
    }
    if (ss.idleTimer) {
      window.clearTimeout(ss.idleTimer);
    }
    ss.idleTimer = window.setTimeout(function () {
      ss.idleTimer = null;
      showScreensaver();
    }, ss.idleMs);
  }

  function onUserActivity() {
    var now = Date.now();
    if (now - ss.lastActivity < 800) {
      return;                       // 高频事件（mousemove/touchmove）节流
    }
    ss.lastActivity = now;
    if (ss.active) {
      hideScreensaver();
    }
    scheduleScreensaver();
  }

  /* ---------------- 升级遮罩 ---------------- */
  function hideUpgrade() {
    var box = $("upgrade");
    if (!box) {
      return;
    }
    box.hidden = true;
    box.classList.remove("error");
    scheduleScreensaver();
  }

  function showUpgrade(payload) {
    var box = $("upgrade");
    if (!box) {
      return;
    }
    var state = payload && payload.state;
    if (!state || state === "idle") {
      hideUpgrade();
      return;
    }

    var version = clampText(payload.version, 20);
    var current = clampText(payload.current, 20);
    box.hidden = false;
    box.classList.toggle("error", state === "failed");
    if (ss.idleTimer) {
      window.clearTimeout(ss.idleTimer);
      ss.idleTimer = null;
    }
    hideScreensaver();

    var back = $("upgrade-back");
    var fill = $("upgrade-fill");
    if (back) {
      back.hidden = state !== "failed";
    }
    if (fill) {
      fill.style.width = Math.max(0, Math.min(100, Number(payload.percent) || 0)) + "%";
    }

    if (state === "downloading") {
      setText($("upgrade-title"), "正在下载更新包");
      setText($("upgrade-msg"), version
        ? ("新版本 v" + version + (current ? "（当前 v" + current + "）" : ""))
        : "正在获取更新内容…");
      setText($("upgrade-detail"), "升级期间请勿关闭设备，完成后将自动重启");
    } else if (state === "installing") {
      setText($("upgrade-title"), "正在安装更新");
      setText($("upgrade-msg"), version ? ("正在安装 v" + version) : "正在安装更新内容…");
      setText($("upgrade-detail"), clampText(payload.detail, 200) || "安装期间请勿断电");
    } else if (state === "done") {
      setText($("upgrade-title"), "升级完成");
      setText($("upgrade-msg"), version ? ("已升级到 v" + version) : "升级已完成");
      setText($("upgrade-detail"), "终端即将自动重启…");
    } else if (state === "failed") {
      setText($("upgrade-title"), "升级未完成");
      setText($("upgrade-msg"), clampText(payload.error, 120) || "更新失败，继续使用当前版本");
      setText($("upgrade-detail"), clampText(payload.detail, 200));
    } else {
      hideUpgrade();
    }
  }

  /* ---------------- Python → 页面 ---------------- */
  var Kiosk = {
    receive: function (kind, payload) {
      switch (kind) {
        case "boot":
          if (payload && typeof payload === "object") {
            var serviceName = clampText(payload.service, 24) || "公众服务终端";
            setText($("service-name"), serviceName);
            setText($("ss-brand"), serviceName);
            setText($("footer-version"), "v" + clampText(payload.version, 12));
            setText($("footer-mode"),
              payload.backendMode === "demo" ? "后端：演示模式" : "后端：" + clampText(payload.backendMode, 10));
            if (payload.screensaver && payload.screensaver.enabled) {
              ss.enabled = true;
              var idle = Number(payload.screensaver.idle);
              if (isFinite(idle) && idle >= 10) {
                ss.idleMs = idle * 1000;
              }
              scheduleScreensaver();
            }
          }
          hideBoot();
          break;
        case "system":
          renderSystem(payload);
          break;
        case "peripherals":
          renderPeripherals(payload);
          break;
        case "serviceStatus":
          if (payload && typeof payload === "object") {
            var ok = Boolean(payload.state) && payload.state !== "offline";
            renderBackendTag(ok, ok ? "在线" : "离线");
            setText($("service-window"), clampText(payload.window, 12) || "--");
            setText($("service-updated"), clampText(payload.updated, 20) || "--");
            setText($("service-notice"), clampText(payload.notice, 80) || "");
          }
          break;
        case "lookup":
          setBusy(false);
          if (payload && payload.ok) {
            showRecord(payload.data);
          } else {
            showMessage((payload && payload.error) || "查询失败", "err");
          }
          break;
        case "print":
          if (payload && payload.ok && payload.data) {
            showMessage("已提交打印申请：" + clampText(payload.data.job_id, 24), "ok");
          } else {
            showMessage((payload && payload.error) || "打印申请失败", "err");
          }
          break;
        case "card":
          setBusy(false);
          if (payload && payload.ok && payload.data) {
            showMessage("读卡验证通过（尾号 " + clampText(payload.data.masked, 12) + "）", "ok");
          } else {
            showMessage((payload && payload.error) || "读卡验证失败", "err");
          }
          break;
        case "busy":
          if (payload && payload.action === "lookup") {
            setBusy(true);
          }
          break;
        case "keyboardState":
          if (payload && payload.visible === false) {
            showKeyboard(false);
          }
          break;
        case "exitState":
          setExitBusy(false);
          if (payload && payload.ok) {
            setText($("exit-msg"), "校验通过，正在退出…");
            var exitButton = $("exit-confirm");
            if (exitButton) {
              exitButton.disabled = true;
              exitButton.textContent = "正在退出…";
            }
            // 进程即将结束，先收起页内键盘避免遮挡提示
            showKeyboard(false);
          } else {
            var pinInput = $("exit-pin");
            if (pinInput) {
              pinInput.value = "";
              try {
                pinInput.focus();
              } catch (err) {
                /* ignore */
              }
            }
            updateKbTarget();
            setText($("exit-msg"), (payload && payload.error) || "校验失败，请重试");
          }
          break;
        case "notice":
          showMessage((payload && payload.text) || "", payload && payload.level === "err" ? "err" : "");
          break;
        case "handwriteResult":
          if (payload && payload.ok && payload.chars && payload.chars.length) {
            hwShowCandidates(payload.chars);
            showMessage("请从下方候选里选择要输入的字");
          } else {
            // 引擎不可用/没认出：用内置字模兜底，至少给出候选
            hwFallback((payload && payload.error) || "手写识别失败，请重试");
          }
          break;
        case "screensaverPlaylist":
          ss.items = normalizePlaylist(payload);
          if (ss.active) {
            ss.index = 0;
            playScreenNext();
          }
          break;
        case "upgradeState":
          showUpgrade(payload);
          break;
        default:
          break;
      }
    }
  };

  window.Kiosk = Kiosk;
  // Python 侧 Esc / 管理入口通过该函数打开退出校验框
  window.kioskShowExitPrompt = showExitPrompt;

  /* ---------------- 启动 ---------------- */
  function hideBoot() {
    var boot = $("boot");
    if (!boot || boot.hidden) {
      return;
    }
    boot.style.opacity = "0";
    window.setTimeout(function () {
      boot.hidden = true;
    }, 400);
  }

  function bind() {
    var lookup = $("btn-lookup");
    if (lookup) {
      lookup.addEventListener("click", submitLookup);
    }

    var refresh = $("btn-refresh");
    if (refresh) {
      refresh.addEventListener("click", function () {
        send("refresh", {});
      });
    }

    var kbButton = $("btn-keyboard");
    if (kbButton) {
      kbButton.addEventListener("click", function () {
        activeInput = $("code-input");
        showKeyboard(true);
        send("showKeyboard", {});
        updateKbTarget();
      });
    }

    var input = $("code-input");
    if (input) {
      input.addEventListener("focus", function () {
        activeInput = input;
      });
      input.addEventListener("click", function () {
        activeInput = input;
        showKeyboard(true);
        send("showKeyboard", {});
        updateKbTarget();
      });
      input.addEventListener("keydown", function (event) {
        if (event.key === "Enter") {
          event.preventDefault();
          submitLookup();
        }
      });
    }

    // 绑定在整个键盘面板上：收起/清空按钮位于 .kb-head，不在按键网格内。
    var panel = $("keyboard");
    if (panel) {
      panel.addEventListener("click", onKeyClick);
    }

    // 退出 PIN 对话框：提交、取消、点遮罩关闭
    var exitForm = $("exit-form");
    if (exitForm) {
      exitForm.addEventListener("submit", function (event) {
        event.preventDefault();
        submitExitPin();
      });
    }

    var exitCancel = $("exit-cancel");
    if (exitCancel) {
      exitCancel.addEventListener("click", hideExitPrompt);
    }

    var exitGate = $("exit-gate");
    if (exitGate) {
      exitGate.addEventListener("click", function (event) {
        if (event.target === exitGate) {
          hideExitPrompt();
        }
      });
    }

    var exitPin = $("exit-pin");
    if (exitPin) {
      exitPin.addEventListener("keydown", function (event) {
        if (event.key === "Enter") {
          event.preventDefault();
          submitExitPin();
        } else if (event.key === "Escape") {
          event.preventDefault();
          hideExitPrompt();
        }
      });
    }

    // 页脚版本号长按 2 秒：触屏没有键盘时的管理入口
    var version = $("footer-version");
    if (version) {
      var pressTimer = null;
      var cancelPress = function () {
        if (pressTimer) {
          window.clearTimeout(pressTimer);
          pressTimer = null;
        }
      };
      var startPress = function () {
        cancelPress();
        pressTimer = window.setTimeout(function () {
          pressTimer = null;
          showExitPrompt();
        }, 2000);
      };
      version.addEventListener("pointerdown", function (event) {
        if (typeof event.button === "number" && event.button !== 0) {
          return;
        }
        startPress();
      });
      version.addEventListener("pointerup", cancelPress);
      version.addEventListener("pointercancel", cancelPress);
      version.addEventListener("pointerleave", cancelPress);
      // 部分触屏栈只派发 touch 事件
      version.addEventListener("touchstart", startPress);
      version.addEventListener("touchend", cancelPress);
      version.addEventListener("touchcancel", cancelPress);
    }

    // 任意用户活动：重置屏保空闲计时，并在屏保中唤醒
    ["pointerdown", "keydown", "touchstart", "wheel", "mousemove"].forEach(function (name) {
      document.addEventListener(name, onUserActivity, { passive: true });
    });

    // 升级失败时允许运维关闭遮罩，继续使用当前版本营业
    var upgradeBack = $("upgrade-back");
    if (upgradeBack) {
      upgradeBack.addEventListener("click", hideUpgrade);
    }

    document.addEventListener("contextmenu", function (event) {
      event.preventDefault();
    });
    document.addEventListener("gesturestart", function (event) {
      event.preventDefault();
    });
    document.addEventListener("dragstart", function (event) {
      event.preventDefault();
    });
    document.addEventListener("selectstart", function (event) {
      if (event.target && /input/i.test(event.target.tagName)) {
        return;
      }
      event.preventDefault();
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    buildKeyboard();
    bind();
    tickClock();
    window.setInterval(tickClock, 1000);

    if (!handlers) {
      renderBackendTag(false, "未连接");
      setText($("footer-mode"), "本地服务未连接");
      showMessage("本地服务通道不可用，请联系现场工作人员", "err");
    }

    // 兜底：即使 Python 侧 boot 消息没到，也不能让遮罩永久盖住界面
    window.setTimeout(hideBoot, 3500);
    send("refresh", {});
  });
})();
