"""臺北 YouBike 即時監控（HW12，由 HW5 的空站觀察 App 升級）。

分三個分頁：
- 即時監控：TDX 公共自行車即時資料（開發時讀 data/snapshot/ 的快照，不會扣點）
- 11/25 歷史（HW14）：用 DuckDB 查 data/history/ 的 14 個快照（history.py），不呼叫 TDX
- 9/29 歷史快照：HW5 原本的畫面

執行方式：在終端機輸入 solara run app.py
"""

# pyright: reportMissingImports=false
# pyright: reportMissingModuleSource=false
import html
import threading
from datetime import datetime
from pathlib import Path

import folium
import geopandas as gpd
import ipyleaflet
import ipywidgets
import leafmap.foliumap as leafmap
import pandas as pd
import plotly.express as px
import solara
import solara.lab

import history
import tdx

DATA_PATH = Path(__file__).parent / "data" / "my_youbike_w3.csv"
GPKG_PATH = Path(__file__).parent / "data" / "w9_taipei_terrain.gpkg"
縣市 = "Taipei"  # TDX 的縣市代碼
# 頁面開著時多久重新讀一次快取。這不是呼叫 API 的頻率（那由 tdx.py 的 15 分鐘快取決定），
# 只影響快取換新後畫面多快跟上，以及「約 N 分鐘前」多久更新一次。
檢查間隔秒 = 60

# 底圖：內政部國土測繪中心「臺灣通用電子地圖」，不需要金鑰。
# OSM 官方圖磚在 Codespaces 會被擋（瀏覽器沒送 Referer），CARTO 點陣圖磚需要金鑰，所以不用。
NLSC_URL = "https://wmts.nlsc.gov.tw/wmts/EMAP/default/GoogleMapsCompatible/{z}/{y}/{x}"
NLSC_ATT = "© 內政部國土測繪中心 臺灣通用電子地圖"
地圖高度 = "400px"

# 可借車數分級：(下限, 上限, 圖例文字, 顏色)。上限 None 代表沒有上限。
# 0 單獨一級（空站）；其餘切點是三個時段合併後、可借車數 > 0 站點的
# 第 25、50、75 百分位數（4、8、15 台），讓各級站數接近。
# 配色：空站用紅色＋黑框最醒目；其餘用藍色由淺到深，色盲也能靠深淺分辨。
分級表 = [
    (0, 0, "0（空站）", "#d62728"),
    (1, 4, "1–4", "#c6dbef"),
    (5, 8, "5–8", "#6baed6"),
    (9, 15, "9–15", "#2171b5"),
    (16, None, "16 以上", "#08306b"),
]

# 讀檔放在元件外面：App 啟動時只讀一次，切換選項時不會重新讀檔。
# sno、act 指定為字串，避免被自動轉成整數（W3 的 read_json 陷阱，read_csv 也一樣）。
df = pd.read_csv(DATA_PATH, dtype={"sno": str, "act": str})
df = df[df["act"] == "True"]  # 只看營運中的站（這份 CSV 的 act 存成 True/False）

# 時段加上說明（HW3 的決策：09:40 標成「上午」，不標成「通勤」）。
時段說明 = {
    "09/29 02:21": "09/29 02:21（深夜）",
    "09/29 09:40": "09/29 09:40（上午）",
    "09/29 12:41": "09/29 12:41（中午）",
}
df["時段名稱"] = df["時段"].map(時段說明)

時段們 = sorted(df["時段名稱"].unique())
行政區們 = sorted(df["sarea"].unique())

# 即時監控用的行政區對照表：TDX 的資料沒有行政區欄位，用 HW9 的站點 GPKG 對照。
# 只需要 StationUID 與鄉鎮市區兩欄，ignore_geometry=True 不讀座標，讀得比較快。
行政區對照 = gpd.read_file(GPKG_PATH, layer="stations", ignore_geometry=True)
行政區對照 = 行政區對照[["StationUID", "鄉鎮市區"]]

# HW9 之後新設、GPKG 裡沒有的站，手動補上行政區。
# 依據：在 YouBike 站點地圖查到的座標與 TDX 一致；最近的 GPKG 站點分別在大安區（0.04 km）、內湖區（0.15 km）。
# 羅斯福路三段284巷口靠近大安區與中正區的交界，判斷依據只有鄰近站點，不是行政區界線。
補充行政區 = {
    "TPE500106148": "大安區",  # 羅斯福路三段284巷口
    "TPE500108244": "內湖區",  # 文德路210巷30弄
}
未對應文字 = "未對應行政區"

# 11/25 歷史分頁（HW14）：資料概況與鄉鎮清單在 App 啟動時查一次，放在元件外面。
# history.py 匯入時就建好 DuckDB 的表（全站共用一個連線），這裡只是查詢，不會重新讀檔。
歷史概況 = history.資料概況()
歷史鄉鎮們 = history.鄉鎮清單()
# 一個小時只有這麼少的快照時，標成「快照少」：比例只代表一兩個瞬間，代表性比較差。
快照少的上限 = 1
歷史門檻上限 = 5  # 滑桿的最大值；伺服器端檢查也用這個值，兩邊不會不一致
快照少文字 = "快照少（僅供參考）"
快照多文字 = "快照多"
# 配色沿用即時頁「空車」的橘色（Okabe-Ito）；快照少用淺橘＋斜線，色盲也能靠斜線分辨。
歷史長條顏色 = {快照多文字: "#D55E00", 快照少文字: "#F5B58A"}
歷史長條花紋 = {快照多文字: "", 快照少文字: "/"}

# 即時地圖的站點樣式：色盲友善的 Okabe-Ito 色盤，再用「大小」與「空心／實心」當第二種辨識方式。
# 空車、滿站是使用者最需要知道的，畫大、加黑色粗框；正常站占九成以上，畫小、半透明當背景；
# 暫停營運畫成空心圓，就算分不出顏色也看得出來。
# 字典的順序就是畫的順序：後畫的在上面，所以空車放最後，不會被其他站蓋住。
狀態樣式 = {
    "正常": {"fillColor": "#009E73", "fillOpacity": 0.5, "radius": 4, "color": "#009E73", "weight": 0.5},
    "暫停營運": {"fillOpacity": 0, "radius": 6, "color": "#999999", "weight": 2},
    "滿站": {"fillColor": "#0072B2", "fillOpacity": 0.9, "radius": 7, "color": "#000000", "weight": 2.5},
    "空車": {"fillColor": "#D55E00", "fillOpacity": 0.9, "radius": 9, "color": "#000000", "weight": 2.5},
}
臺北市中心 = (25.06, 121.55)

# reactive：值改變時，用到它的元件會自動重新執行。
# 放在元件外面，Page、全部畫面、單區畫面都讀得到同一個值。
門檻 = solara.reactive(0)
時段 = solara.reactive(時段們[0])
行政區 = solara.reactive("全部")
顯示全部 = solara.reactive(False)  # 選「全部」時，地圖要不要畫全部站點（預設關閉，手機較順）
目前分頁 = solara.reactive(0)  # 0＝即時監控，1＝11/25 歷史，2＝9/29 歷史快照
即時行政區 = solara.reactive("全部")  # 即時監控分頁的行政區選單；和歷史分頁的「行政區」分開，切換分頁不互相影響
# 11/25 歷史分頁自己的選單與門檻，和 9/29 分頁的「行政區」「門檻」分開，切換分頁不互相影響。
歷史鄉鎮 = solara.reactive(歷史鄉鎮們[0])
歷史門檻 = solara.reactive(0)

# 手機版面：避免頁面被撐得比螢幕寬。
# 實測（手機模擬，螢幕 394 px）頁面被撐到 700 px，源頭是 Plotly 圖：它一開始量不到寬度，
# 會先用預設的 700 px 畫。外層容器都是 flex，子元素預設「不能比內容窄」（min-width: auto），
# 所以 700 px 會一層層往上撐開整頁。處理方式：
# 1. 讓所有 flex 子元素可以比內容窄（min-width: 0），寬度就不會往上傳。
# 2. Plotly 的容器寬度改成跟父層一樣（100%），超出的部分先藏起來。
# 3. 表格太寬時只在表格內捲動，不撐寬整頁（保險用）。
# 4. 時段按鈕可以換行。
# 5. v-row 預設左右各有 -12 px 的負邊距，實測比螢幕寬 24 px，設成 0。
# 6. 表格（實測統計表 689 px、站點清單 479 px）：文字可以換行、縮小每格留白，縮到螢幕寬度內。
# 7. 大標題置中；螢幕寬度 600 px 以下（手機）時，標題、內文、表格的字縮小。
# 8. CSS 只能把容器限制在螢幕寬度內，Plotly 圖本身還是 700 px（被藏起來）。
#    Plotly 只有在瀏覽器觸發 resize 事件時才會重新量寬度，所以用 重新量寬度() 元件觸發一次。
手機版CSS = """
.v-application__wrap, .solara-content-main, .solara-autorouter-content { max-width: 100vw; }
.v-sheet.d-flex > *, .v-row > * { min-width: 0; }
.plot-box { max-width: 100%; overflow-x: hidden; }
.plot-box .js-plotly-plot, .plot-box .plot-container, .plot-box .svg-container {
    width: 100% !important; max-width: 100% !important;
}
.table-box { max-width: 100%; overflow-x: auto; }
.time-toggle { flex-wrap: wrap; height: auto !important; max-width: 100%; }
.v-row { margin-left: 0 !important; margin-right: 0 !important; }
.table-box th, .table-box td {
    white-space: normal !important; padding: 4px 6px !important; font-size: 13px;
}
.solara-markdown h1 { text-align: center; }
@media (max-width: 600px) {
    .solara-markdown h1 { font-size: 1.5rem; }
    .solara-markdown h3 { font-size: 1.05rem; }
    .solara-markdown p, .solara-markdown li { font-size: 13px; }
    .table-box th, .table-box td { font-size: 12px; }
}
"""


def 分級顏色(可借車數):
    """依分級表，回傳這個可借車數對應的顏色。"""
    for 下限, 上限, _, 顏色 in 分級表:
        if 可借車數 >= 下限 and (上限 is None or 可借車數 <= 上限):
            return 顏色
    return "#999999"


def 轉成GeoJSON(資料):
    """把站點資料轉成 GeoJSON。注意 GeoJSON 的座標順序是 [經度, 緯度]。

    properties 只放點擊時要顯示的欄位（站名、可借車數）。
    """
    features = []
    for _, 列 in 資料.iterrows():
        features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [列["longitude"], 列["latitude"]]},
            "properties": {"站名": 列["sna"], "可借車數": int(列["available_rent_bikes"])},
        })
    return {"type": "FeatureCollection", "features": features}


def 站點樣式(feature):
    """每個圓點的樣式：填色依分級；空站用黑色粗框，其他用細灰框。"""
    可借車數 = feature["properties"]["可借車數"]
    是空站 = 可借車數 == 0
    return {
        "fill": True,  # folium 的 CircleMarker 預設不填色（只有外框），要明確打開
        "fillColor": 分級顏色(可借車數),
        "fillOpacity": 0.9,
        "color": "#000000" if 是空站 else "#555555",
        "weight": 2.5 if 是空站 else 0.8,
    }


def 建立地圖HTML(資料):
    """用 leafmap（folium 後端）畫站點地圖，轉成 HTML 字串。沒有站點時只畫臺北市底圖。"""
    m = leafmap.Map(location=[25.06, 121.55], zoom_start=12, tiles=NLSC_URL, attr=NLSC_ATT, max_zoom=18)
    if len(資料) > 0:
        # marker 改成圓點（預設是圖標，點很密時看不清楚位置）；
        # info_mode="on_click"：點擊站點時彈出站名與可借車數；add_geojson 會自動縮放到站點範圍。
        m.add_geojson(
            轉成GeoJSON(資料),
            layer_name="YouBike 站點",
            info_mode="on_click",
            marker=folium.CircleMarker(radius=7),
            style_function=站點樣式,
        )
    m.add_legend(
        title="可借車數（台）",
        labels=[標籤 for _, _, 標籤, _ in 分級表],
        colors=[顏色 for _, _, _, 顏色 in 分級表],
        position="bottomright",
    )
    return m.to_html()


@solara.component
def 站點地圖(資料):
    """顯示地圖。只有行政區、時段或「顯示全部」改變時才重畫，避免每次操作都重新產生 HTML。"""
    html = solara.use_memo(
        lambda: 建立地圖HTML(資料),
        dependencies=[行政區.value, 時段.value, 顯示全部.value],
    )
    # folium 產生的是完整的 HTML 網頁，用 iframe 嵌進頁面。
    solara.HTML(
        tag="iframe",
        attributes={"srcdoc": html, "style": f"width:100%;height:{地圖高度};border:0"},
    )
    solara.Markdown(f"地圖站點數：{len(資料)}（{時段.value}，點擊站點可看站名與可借車數）")


@solara.component
def 地圖區():
    """依目前選的行政區與時段挑出站點，再交給站點地圖。"""
    當時 = df[df["時段名稱"] == 時段.value]
    if 行政區.value != "全部":
        站點地圖(當時[當時["sarea"] == 行政區.value])
        return

    solara.Switch(label=f"顯示全部站點（{len(當時)} 站，手機上可能比較慢）", value=顯示全部)
    if 顯示全部.value:
        站點地圖(當時)
    else:
        # 先顯示沒有站點的底圖，並用醒目的警告框提醒怎麼讓站點出現。
        solara.Warning(
            "地圖目前沒有顯示站點！請在上方「選擇行政區」選一區，或打開「顯示全部站點」開關。",
            icon=True,
        )
        站點地圖(當時.iloc[0:0])


def 計算指標(資料, 分組欄位, 門檻值):
    """依分組欄位計算站數、空站數、空站比例、滿站數、滿站比例、權重有車率。

    空站：可借車 <= 門檻值（預設 0）；滿站：可還空位 = 0。
    權重有車率 = Σ可借 ÷ Σ可用格位（可借＋可還），等於把每站有車率用可用格位數加權平均。
    """
    資料 = 資料.assign(
        空站=資料["available_rent_bikes"] <= 門檻值,
        滿站=資料["available_return_bikes"] == 0,
        可用格位=資料["available_rent_bikes"] + 資料["available_return_bikes"],
    )
    表 = 資料.groupby(分組欄位).agg(
        站數=("sno", "size"),
        空站數=("空站", "sum"),
        滿站數=("滿站", "sum"),
        可借總數=("available_rent_bikes", "sum"),
        可用格位總數=("可用格位", "sum"),
    )
    表["空站比例"] = (表["空站數"] / 表["站數"]).round(3)
    表["滿站比例"] = (表["滿站數"] / 表["站數"]).round(3)
    表["權重有車率"] = (表["可借總數"] / 表["可用格位總數"]).round(3)
    欄位順序 = ["站數", "空站數", "空站比例", "滿站數", "滿站比例", "權重有車率"]
    return 表[欄位順序].reset_index()


def 比例長表(表):
    """把三個比例欄位轉成長表（一列＝一個時段的一個指標），給分組長條圖使用。"""
    return 表.melt(
        id_vars="時段名稱",
        value_vars=["空站比例", "滿站比例", "權重有車率"],
        var_name="指標",
        value_name="比例",
    )


@solara.component_vue("resize_fix.vue")
def 重新量寬度():
    """觸發瀏覽器的 resize 事件，讓 Plotly 圖配合螢幕寬度（說明見 resize_fix.vue）。"""


def 點擊長條(資料):
    """在「全部」畫面點某一區的長條，就切換到那一區（下拉選單也會跟著變）。"""
    # 橫向長條圖的行政區名稱在 Y 軸，所以讀 ys。
    點到的區們 = 資料["points"]["ys"]
    if 點到的區們:
        行政區.value = 點到的區們[0]


@solara.component
def 全部畫面():
    """選「全部」時：依上方選的時段，比較各區的空站比例。"""
    當時 = df[df["時段名稱"] == 時段.value]
    表 = 計算指標(當時, "sarea", 門檻.value)
    表 = 表.sort_values("空站比例", ascending=False)

    圖 = px.bar(
        表,
        x="空站比例",
        y="sarea",
        orientation="h",
        labels={"sarea": "", "空站比例": "空站比例"},
    )
    # 每區給 30 px 高度，行政區名稱才不會被 Plotly 自動隔行省略；換成區數更多的縣市也適用。
    # 留白縮小（margin），手機上才有空間畫長條。
    圖.update_layout(
        yaxis={"categoryorder": "total ascending"},
        xaxis_tickformat=".0%",
        height=80 + 30 * len(表),
        margin={"l": 10, "r": 10, "t": 10, "b": 40},
    )
    # 標題放在圖外面用文字顯示：Plotly 的標題不會換行，手機上會被切掉。
    solara.Markdown(f"### {時段.value}：各區空站比例\n可借車 ≤ {門檻.value} 算空站（只算營運中的站）。"
                    "點某一區的長條，可以直接查看該區各時段的狀況。")
    with solara.Column(classes=["plot-box"]):
        solara.FigurePlotly(圖, on_click=點擊長條)
        重新量寬度()

    # 表格的欄名改成中文（圖表仍用原本的 sarea 欄位）。
    with solara.Column(classes=["table-box"]):
        solara.DataFrame(表.rename(columns={"sarea": "行政區"}))


@solara.component
def 單區畫面(區名):
    """選某一區時：看這個區在各時段的狀況。"""
    solara.Markdown(f"### {區名}：各時段狀況\n空站比例、滿站比例與權重有車率（可借車 ≤ {門檻.value} 算空站，"
                    "只算營運中的站）。灰底＝地圖目前的時段。")

    該區 = df[df["sarea"] == 區名]
    表 = 計算指標(該區, "時段名稱", 門檻.value)

    # barmode="group"：同一個時段的三個指標並排；text_auto 把數值直接標在長條上。
    圖 = px.bar(
        比例長表(表),
        x="時段名稱",
        y="比例",
        color="指標",
        barmode="group",
        text_auto=".1%",
        labels={"時段名稱": "", "比例": "比例", "指標": ""},
    )
    # 圖例改放在圖的上方、橫向排列（放右側會占掉手機一半寬度）；留白縮小。
    圖.update_layout(
        yaxis_tickformat=".0%",
        legend={"orientation": "h", "yanchor": "bottom", "y": 1.02, "x": 0},
        margin={"l": 10, "r": 10, "t": 40, "b": 10},
    )
    # 類別軸的第 i 個類別位在 x = i，前後各延伸 0.5 就是整個類別的寬度。
    i = list(表["時段名稱"]).index(時段.value)
    圖.add_vrect(x0=i - 0.5, x1=i + 0.5, fillcolor="gray", opacity=0.15, line_width=0)
    with solara.Column(classes=["plot-box"]):
        solara.FigurePlotly(圖)
        重新量寬度()

    with solara.Column(classes=["table-box"]):
        solara.DataFrame(表)

    站點清單(區名)


def 整理站點清單(資料):
    """挑出站名、可借、可還三欄並改成中文欄名，依可借車數由少到多排序（空站排最前面）。"""
    清單 = 資料[["sna", "available_rent_bikes", "available_return_bikes"]]
    清單 = 清單.rename(columns={"sna": "站名", "available_rent_bikes": "可借車數", "available_return_bikes": "可還空位"})
    # 每一站都以「YouBike2.0_」開頭，拿掉可以讓表格在手機上窄一點。
    清單["站名"] = 清單["站名"].str.replace("YouBike2.0_", "", regex=False)
    return 清單.sort_values("可借車數").reset_index(drop=True)


@solara.component
def 站點清單(區名):
    """這一區在目前時段的每一站，會隨時段切換更新，和地圖上的點一一對應。"""
    該區當時 = df[(df["sarea"] == 區名) & (df["時段名稱"] == 時段.value)]
    solara.Markdown(f"### {時段.value}：{區名}各站（{len(該區當時)} 站，可借車數由少到多）")
    with solara.Column(classes=["table-box"]):
        solara.DataFrame(整理站點清單(該區當時), items_per_page=10)


def 加上行政區(表):
    """替 TDX 的站點表加上「行政區」欄位。

    先用 HW9 的 GPKG 對照，再用 補充行政區 補上新設站；兩者都沒有的站標成「未對應行政區」。
    """
    表 = 表.merge(行政區對照, on="StationUID", how="left")
    表 = 表.rename(columns={"鄉鎮市區": "行政區"})
    表["行政區"] = 表["行政區"].fillna(表["StationUID"].map(補充行政區))
    表["行政區"] = 表["行政區"].fillna(未對應文字)
    return 表


def 轉成即時GeoJSON(表):
    """把 TDX 的站點表轉成 GeoJSON（座標順序是 [經度, 緯度]）。properties 放點擊時要顯示的欄位。"""
    features = []
    for _, 列 in 表.iterrows():
        features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [float(列["經度"]), float(列["緯度"])]},
            "properties": {
                "StationUID": 列["StationUID"],
                "站名": 列["站名"],
                "行政區": 列["行政區"],
                "狀態": 列["狀態"],
                # 可空整數的空值（pd.NA）不能轉成 JSON，先換成 None
                "可借車": None if pd.isna(列["可借車"]) else int(列["可借車"]),
                "可還空位": None if pd.isna(列["可還空位"]) else int(列["可還空位"]),
            },
        })
    return {"type": "FeatureCollection", "features": features}


def 建立即時地圖():
    """建立 ipyleaflet 地圖：底圖＋四種狀態各一個圖層（先放空的，資料之後再換進去）。

    回傳 (地圖, 圖層們)，圖層們是 {狀態: GeoJSON 圖層}。
    """
    底圖 = ipyleaflet.TileLayer(url=NLSC_URL, attribution=NLSC_ATT)
    # scroll_wheel_zoom：ipyleaflet 預設關閉滑鼠滾輪縮放（為了 Jupyter 捲動頁面時不被地圖攔截），
    # 這裡打開，和 folium、Google Maps 的操作習慣一致。手機的兩指縮放（touch_zoom）預設就是開的。
    地圖 = ipyleaflet.Map(center=臺北市中心, zoom=12, max_zoom=18, basemap=底圖, scroll_wheel_zoom=True)
    地圖.layout.height = 地圖高度

    # 點擊站點時的資訊框：開在站點旁邊（Popup），不是放在地圖角落。整張地圖共用一個，點別站時換內容和位置。
    資訊內容 = ipywidgets.HTML()
    資訊框 = ipyleaflet.Popup(child=資訊內容, close_button=True, auto_close=False)

    def 點擊站點(feature, **其他):
        """點到某一站：把資訊框移到這一站並換上它的資料。"""
        經度, 緯度 = feature["geometry"]["coordinates"]
        資訊內容.value = 站點資訊HTML(feature["properties"])
        if 資訊框 in 地圖.layers:
            地圖.remove(資訊框)  # 先拿掉再加回去，資訊框才會在新位置重新打開
        資訊框.location = (緯度, 經度)
        地圖.add(資訊框)

    圖層們 = {}
    for 狀態, 樣式 in 狀態樣式.items():
        空的 = {"type": "FeatureCollection", "features": []}
        圖層 = ipyleaflet.GeoJSON(data=空的, point_style=樣式, name=狀態)
        圖層.on_click(點擊站點)
        地圖.add(圖層)
        圖層們[狀態] = 圖層
    return 地圖, 圖層們


def 站點資訊HTML(屬性):
    """點擊站點時顯示的文字。站名用 html.escape，避免站名裡的特殊符號弄亂版面。"""
    可借 = "無資料" if 屬性["可借車"] is None else f"{屬性['可借車']} 輛"
    可還 = "無資料" if 屬性["可還空位"] is None else f"{屬性['可還空位']} 格"
    return (f"<b>{html.escape(屬性['站名'])}</b><br>"
            f"{屬性['行政區']}｜{屬性['狀態']}<br>"
            f"可借車：{可借}<br>可還空位：{可還}")


def 範圍(表):
    """站點表的經緯度範圍，格式是 fit_bounds 要的 [[南, 西], [北, 東]]。

    前後各加 0.003 度（約 300 公尺）的邊，邊緣的站才不會貼在地圖邊上。
    """
    邊 = 0.003
    return [
        [float(表["緯度"].min()) - 邊, float(表["經度"].min()) - 邊],
        [float(表["緯度"].max()) + 邊, float(表["經度"].max()) + 邊],
    ]


def 圖例HTML(表):
    """地圖下方的圖例：用和地圖一樣的大小、顏色、空心／實心畫出圓點，並寫出文字與站數。

    ipyleaflet 內建的圖例只能表示顏色，表示不了大小和空心，所以自己用 SVG 畫。
    """
    站數 = 表["狀態"].value_counts()
    項目們 = []
    for 狀態 in ["空車", "滿站", "正常", "暫停營運"]:
        樣式 = 狀態樣式[狀態]
        r = 樣式["radius"]
        填色 = 樣式.get("fillColor", "none")
        圓 = (f'<svg width="22" height="22"><circle cx="11" cy="11" r="{r}" fill="{填色}" '
             f'fill-opacity="{樣式["fillOpacity"]}" stroke="{樣式["color"]}" stroke-width="{樣式["weight"]}"/></svg>')
        項目們.append(f'<span style="display:inline-flex;align-items:center;margin-right:12px;white-space:nowrap">'
                    f'{圓}{狀態} {站數.get(狀態, 0)} 站</span>')
    return '<div style="display:flex;flex-wrap:wrap">' + "".join(項目們) + "</div>"


@solara.component
def 即時地圖(表, 資料時間, 區名):
    """即時站點地圖。地圖只建一次，之後只換圖層的資料，不重建地圖。

    - 資料時間或行政區改變：把新資料換進各圖層。
    - 只有行政區改變：地圖移到該區（資料自動更新時不移動，使用者看到的範圍不會被打斷）。
    """
    地圖, 圖層們 = solara.use_memo(建立即時地圖, dependencies=[])

    def 換上新資料():
        for 狀態, 圖層 in 圖層們.items():
            圖層.data = 轉成即時GeoJSON(表[表["狀態"] == 狀態])

    def 移到該區():
        for 圖層 in list(地圖.layers):
            if isinstance(圖層, ipyleaflet.Popup):
                地圖.remove(圖層)  # 換區時關掉資訊框，避免它指著已經不顯示的站
        if 區名 == "全部":
            地圖.center = 臺北市中心
            地圖.zoom = 12
        elif len(表) > 0:
            地圖.fit_bounds(範圍(表))

    solara.use_effect(換上新資料, dependencies=[資料時間, 區名])
    solara.use_effect(移到該區, dependencies=[區名])

    solara.Column(children=[地圖])  # 把建好的 ipyleaflet 地圖放進版面
    solara.HTML(tag="div", unsafe_innerHTML=圖例HTML(表))
    solara.Markdown("<small>大圓＝空車、中圓＝滿站、小圓＝正常、空心圓＝暫停營運。</small>")


def 計算即時指標(表):
    """計算三個摘要指標。分母都是「營運中的站」：暫停營運的站借不到也還不了，算進分母會讓比例看起來偏低。

    權重有車率（沿用 HW5）＝ Σ可借車 ÷ Σ(可借車＋可還空位)，等於用每站的可用格位數加權平均有車率。
    可借車或可還空位缺值的站，sum() 會自動略過（不是當成 0）。
    """
    營運中 = 表[表["狀態"] != "暫停營運"]
    可借總數 = int(營運中["可借車"].sum())
    可還總數 = int(營運中["可還空位"].sum())
    可用格位 = 可借總數 + 可還總數
    return {
        "營運中站數": len(營運中),
        "暫停營運站數": len(表) - len(營運中),
        "空車站數": int((營運中["狀態"] == "空車").sum()),
        "滿站站數": int((營運中["狀態"] == "滿站").sum()),
        "可借總數": 可借總數,
        "可用格位": 可用格位,
        "權重有車率": 可借總數 / 可用格位 if 可用格位 > 0 else None,
    }


def 卡片HTML(標題, 數值, 說明):
    """一張指標卡片：標題、大字數值、小字說明（分母寫在說明裡）。"""
    return (
        '<div style="flex:1 1 150px;border:1px solid #ccc;border-radius:8px;padding:8px 12px;margin:4px">'
        f'<div style="font-size:14px;color:#555">{標題}</div>'
        f'<div style="font-size:24px;font-weight:bold">{數值}</div>'
        f'<div style="font-size:12px;color:#666">{說明}</div>'
        "</div>"
    )


def 比例文字(分子, 分母):
    """分母是 0 時顯示「—」，避免除以 0。"""
    return "—" if 分母 == 0 else f"{分子 / 分母:.1%}"


@solara.component
def 摘要指標(表, 區名):
    """地圖上方的三張指標卡片，跟著行政區選單改變。手機上卡片會自動換行。"""
    指標 = 計算即時指標(表)
    營運中 = 指標["營運中站數"]
    範圍文字 = "臺北市" if 區名 == "全部" else 區名
    分母說明 = f"分母：{範圍文字}營運中 {營運中} 站（不含暫停營運 {指標['暫停營運站數']} 站）"

    有車率 = "—" if 指標["權重有車率"] is None else f"{指標['權重有車率']:.1%}"
    卡片們 = [
        卡片HTML("空車站", f"{指標['空車站數']} 站（{比例文字(指標['空車站數'], 營運中)}）", 分母說明),
        卡片HTML("滿站", f"{指標['滿站站數']} 站（{比例文字(指標['滿站站數'], 營運中)}）", 分母說明),
        卡片HTML("權重有車率", 有車率,
                f"可借車 {指標['可借總數']} 輛 ÷ 可用格位 {指標['可用格位']} 格（可借＋可還，只算營運中的站）"),
    ]
    solara.HTML(tag="div", unsafe_innerHTML='<div style="display:flex;flex-wrap:wrap">' + "".join(卡片們) + "</div>")


def 計算各區即時指標(表):
    """即時版的各區統計（HW5 的 計算指標() 讀 CSV 欄位，即時資料的欄位不同，所以另外寫）。

    每個行政區各呼叫一次 計算即時指標()，和摘要卡片用同一個函式，兩邊的算法一定一致。
    分母都是各區的營運中站數（不含暫停營運）。依空車比例由高到低排序。
    """
    列們 = []
    for 區名, 該區 in 表.groupby("行政區"):
        指標 = 計算即時指標(該區)
        營運中 = 指標["營運中站數"]
        列們.append({
            "行政區": 區名,
            "營運中站數": 營運中,
            "空車站數": 指標["空車站數"],
            "空車比例": 指標["空車站數"] / 營運中 if 營運中 > 0 else None,
            "滿站站數": 指標["滿站站數"],
            "滿站比例": 指標["滿站站數"] / 營運中 if 營運中 > 0 else None,
            "權重有車率": 指標["權重有車率"],
        })
    各區 = pd.DataFrame(列們)
    return 各區.sort_values("空車比例", ascending=False).reset_index(drop=True)


def 轉成百分比表(各區):
    """表格顯示用：三個比例欄位轉成「12.3%」的文字（圖表仍用原本的數值）。"""
    顯示 = 各區.copy()
    for 欄 in ["空車比例", "滿站比例", "權重有車率"]:
        顯示[欄] = 顯示[欄].map(lambda x: "—" if pd.isna(x) else f"{x:.1%}")
    return 顯示


def 點擊即時長條(資料):
    """點某一區的長條，就切換到那一區（地圖、卡片跟著變）。設定的是即時行政區，不影響歷史分頁。"""
    # 橫向長條圖的行政區名稱在 Y 軸，所以讀 ys。
    點到的區們 = 資料["points"]["ys"]
    if 點到的區們:
        即時行政區.value = 點到的區們[0]


@solara.component
def 即時各區畫面(表):
    """選「全部」時，地圖下方比較各區的空車比例：長條圖＋統計表。"""
    各區 = 計算各區即時指標(表)

    圖 = px.bar(
        各區,
        x="空車比例",
        y="行政區",
        orientation="h",
        labels={"行政區": "", "空車比例": "空車比例"},
        color_discrete_sequence=[狀態樣式["空車"]["fillColor"]],  # 和地圖上的空車同色
    )
    # 以下設定沿用 HW5 調好的做法：每區 30 px 高、手機上留白縮小。
    圖.update_layout(
        yaxis={"categoryorder": "total ascending"},
        xaxis_tickformat=".0%",
        height=80 + 30 * len(各區),
        margin={"l": 10, "r": 10, "t": 10, "b": 40},
    )
    # 說明放在圖外面：Plotly 的標題不會換行，手機上會被切掉。
    solara.Markdown("### 各區空車比例\n空車比例＝空車站數 ÷ 各區營運中站數（不含暫停營運）。"
                    "點某一區的長條，可以切換到該區。")
    with solara.Column(classes=["plot-box"]):
        solara.FigurePlotly(圖, on_click=點擊即時長條)
        重新量寬度()

    with solara.Column(classes=["table-box"]):
        solara.DataFrame(轉成百分比表(各區))


def 多久以前(時間, 現在):
    """把時間差寫成「約 N 分鐘前／小時前／天前」，讓使用者一眼看出資料新不新。"""
    分鐘 = int((現在 - 時間).total_seconds() // 60)
    if 分鐘 < 1:
        return "不到 1 分鐘前"
    if 分鐘 < 60:
        return f"約 {分鐘} 分鐘前"
    if 分鐘 < 60 * 24:
        return f"約 {分鐘 // 60} 小時前"
    return f"約 {分鐘 // (60 * 24)} 天前"


def 狀態文字(結果, 現在):
    """依 tdx.取得即時資料() 的結果，決定狀態列的種類與文字。回傳 (種類, 文字)。

    種類：「快照」（開發模式，或剛啟動就失敗、手上沒有任何即時資料）
         「失敗」（之前成功過，這次更新失敗，顯示的是上一次成功的資料）
         「即時」（正常）
    資料時間是 TDX 的 UpdateTime（平臺更新資料的時間），不是我們的抓取時間。
    """
    資料時間 = 結果["資料時間"]
    時間文字 = f"{資料時間:%Y-%m-%d %H:%M}（{多久以前(資料時間, 現在)}）"

    if 結果["抓取時間"] is None:
        原因 = 結果["錯誤"] or "開發模式（沒有設定 TDX_MODE=live）"
        return "快照", f"目前顯示的是快照，不是即時資料。原因：{原因}。快照的資料時間：{時間文字}"

    if 結果["錯誤"]:
        return "失敗", (f"{結果['錯誤']}。目前顯示的是上一次成功取得的資料，不是最新資料。"
                      f"資料時間：{時間文字}｜下次重試：{結果['下次更新']:%H:%M} 之後")

    # 「之後」：快取到期後，要有人開著頁面才會真的去抓（有人看才抓），所以不保證剛好在這個時間更新。
    return "即時", f"即時資料｜資料時間：{時間文字}｜下次更新：{結果['下次更新']:%H:%M} 之後"


def use_定時檢查(間隔秒):
    """頁面開著時，每隔「間隔秒」讓元件重新執行一次（只是重新讀快取，不一定呼叫 API）。

    這不是背景輪詢：計時器是在元件「出現在畫面上」時才建立，屬於這位使用者的這個頁面；
    元件被移除（關掉頁面、切到歷史分頁、斷線 2 分鐘後工作階段被結束）時，use_effect 的清除函式會讓它停止。
    沒有人開著頁面，就沒有任何計時器在跑。要不要呼叫 TDX，由 tdx.py 全站共用的 15 分鐘快取決定。
    """
    次數, 設定次數 = solara.use_state(0)

    def 開始計時():
        停止 = threading.Event()

        def 計時():
            # wait() 等到時間到會回傳 False，繼續迴圈；停止.set() 之後回傳 True，迴圈結束。
            while not 停止.wait(間隔秒):
                設定次數(lambda n: n + 1)  # 狀態改變 → 元件重新執行 → 重新讀快取

        threading.Thread(target=計時, daemon=True).start()
        return 停止.set  # 清除函式：元件被移除時呼叫，計時器停止

    solara.use_effect(開始計時, dependencies=[])
    return 次數


@solara.component
def 資料狀態列(結果):
    """頁面最上方的資料狀態：快照是橘色、更新失敗是紅色、正常是藍色。"""
    種類, 文字 = 狀態文字(結果, datetime.now(tdx.TW))
    文字 += f"（頁面開著時每 {檢查間隔秒 // 60} 分鐘自動檢查一次）"
    if 種類 == "快照":
        solara.Warning(文字)
    elif 種類 == "失敗":
        solara.Error(文字)
    else:
        solara.Info(文字)


@solara.component
def 資料說明(結果, 表):
    """分頁最下方的資料來源與說明（資料來源與授權的寫法沿用課堂範例）。"""
    未對應站數 = int((表["行政區"] == 未對應文字).sum())
    solara.Markdown(
        "資料來源：運輸資料流通服務平臺（TDX）公共自行車站點與即時車位資料，"
        "依政府資料開放授權條款第 1 版使用。底圖：臺灣通用電子地圖，© 內政部國土測繪中心。  \n"
        f"本次啟動後呼叫 TDX {結果['呼叫次數']} 次；即時資料中有 {結果['沒有座標']} 站在站點資料裡找不到座標，未畫在地圖上。  \n"
        f"行政區：依 HW9 的站點對照表，另外手動補上 {len(補充行政區)} 個新設站；目前有 {未對應站數} 站無法對應行政區。  \n"
        f"快取：全站共用，{tdx.快取分鐘} 分鐘內不重複呼叫 TDX；資料時間是 TDX 的更新時間（UpdateTime），不是抓取時間。"
    )


@solara.component
def 即時監控分頁():
    """TDX 即時資料：資料狀態、行政區選單、摘要指標、狀態地圖、各區比較、資料說明。"""
    use_定時檢查(檢查間隔秒)  # 每分鐘重新執行這個元件一次，下面這行就會重新讀快取
    結果 = tdx.取得即時資料(縣市)
    表 = 加上行政區(結果["表"])

    資料狀態列(結果)

    # 行政區選單：選某一區時，地圖只顯示該區的站並移過去。
    區們 = ["全部"] + sorted(表["行政區"].unique())
    solara.Select("選擇行政區", values=區們, value=即時行政區)
    if 即時行政區.value == "全部":
        顯示的站 = 表
    else:
        顯示的站 = 表[表["行政區"] == 即時行政區.value]

    摘要指標(顯示的站, 即時行政區.value)
    即時地圖(顯示的站, 結果["資料時間"], 即時行政區.value)

    # 各區比較只在選「全部」時顯示（用沒有篩選過的全部站點）。
    if 即時行政區.value == "全部":
        即時各區畫面(表)

    資料說明(結果, 表)


@solara.component
def 歷史快照分頁():
    """HW5 原本的畫面：2026-09-29 三個時段的快照。"""
    solara.Markdown("### 9/29 歷史快照（HW5）\n這個分頁是 2026-09-29 的三個時段快照，**不是即時資料**。")

    # 電腦（中等寬度以上）：左 5 格放控制項與地圖、右 7 格放圖表與表格；
    # 手機：每欄都占滿 12 格，自動變成上下排列（篩選 → 地圖 → 圖表 → 表格）。
    # min-width: 0：欄位預設會被裡面最寬的內容撐開，設成 0 才會乖乖縮到螢幕寬度。
    欄位樣式 = {"min-width": "0", "max-width": "100%"}
    with solara.ColumnsResponsive(default=12, medium=[5, 7]):
        with solara.Column(style=欄位樣式):
            solara.Select("選擇行政區", values=["全部"] + 行政區們, value=行政區)
            solara.ToggleButtonsSingle(value=時段, values=時段們, dense=True, classes=["time-toggle"])
            solara.SliderInt("空站門檻：可借車 ≤", value=門檻, min=0, max=5)
            solara.Markdown("<small>空站門檻只影響空站比例，不影響地圖分級。</small>")
            地圖區()
        with solara.Column(style=欄位樣式):
            if 行政區.value == "全部":
                全部畫面()
            else:
                單區畫面(行政區.value)

    # 資料時間是 snapshot_time（抓取時間），三個快照都在 2026-09-29（星期二）。
    solara.Markdown(
        "- 資料來源：臺北市資料大平臺「YouBike2.0 臺北市公共自行車即時資訊」，"
        "依政府資料開放授權條款第 1 版使用。\n"
        "- 資料時間：2026-09-29（二）02:21（深夜）、09:40（上午）、12:41（中午）三個時段的快照。\n"
        "- 只計入營運中的站（暫停營運的 27 站不列入）。\n"
        "- 臺大公館校區為資料原始分區，跨大安、中正區，未併入行政區。\n"
        "- 這個分頁的行政區是原始資料的 sarea（含臺大公館校區）；「即時監控」分頁的行政區來自 HW9 的站點對照表"
        "（12 區，臺大公館校區的站分到大安區與中正區），兩者不同。\n"
        "- 底圖：內政部國土測繪中心「臺灣通用電子地圖」。\n"
        "- 地圖分級：0 台（空站）單獨一級；其餘依三個時段合併後、可借車數大於 0 的站點的"
        "第 25、50、75 百分位數（4、8、15 台）切成 1–4、5–8、9–15、16 以上四級。"
        "分級固定，不隨空站門檻改變。"
    )


def 時間文字(時間):
    """把 DuckDB 回傳的時間寫成「2026-11-25 15:50」。history.py 已轉成臺灣時間，這裡只排版。"""
    return 時間.strftime("%Y-%m-%d %H:%M")


def 加上歷史標籤(表):
    """在 鄉鎮小時() 的結果加上畫圖用的欄位：橫軸文字、資料量分類、長條上的文字。"""
    表 = 表.copy()
    表["小時標籤"] = 表["小時"].astype(str) + " 點"
    表["資料量"] = 表["快照數"].map(lambda n: 快照少文字 if n <= 快照少的上限 else 快照多文字)
    表["長條文字"] = [f"{比例:.2%}<br>{n} 個快照" for 比例, n in zip(表["空車比例"], 表["快照數"])]
    return 表


def 建立歷史圖(表):
    """長條＝選到的區，折線＝全臺北市。快照少的小時用淺色＋斜線，提醒使用者這一格代表性較差。"""
    圖 = px.bar(
        表,
        x="小時標籤",
        y="空車比例",
        color="資料量",
        pattern_shape="資料量",
        color_discrete_map=歷史長條顏色,
        pattern_shape_map=歷史長條花紋,
        category_orders={"小時標籤": list(表["小時標籤"]), "資料量": [快照多文字, 快照少文字]},
        labels={"小時標籤": "", "空車比例": "空車比例", "資料量": ""},
    )
    圖.add_scatter(
        x=表["小時標籤"],
        y=表["全縣市比例"],
        mode="lines+markers",
        name="全臺北市",
        line={"color": "#000000", "dash": "dash"},
        marker={"symbol": "diamond", "size": 9},
    )
    # 上方留 25% 的空間：標籤移到長條上方時（見 加上長條標籤）才不會超出圖框。
    # 圖例放上方橫排（放右側會占掉手機一半寬度）。
    最高 = max(表["空車比例"].max(), 表["全縣市比例"].max())
    y軸上限 = 最高 * 1.25 + 0.005
    圖.update_layout(
        yaxis={"tickformat": ".0%", "range": [0, y軸上限]},
        legend={"orientation": "h", "yanchor": "bottom", "y": 1.02, "x": 0},
        margin={"l": 10, "r": 10, "t": 40, "b": 10},
        height=380,
    )
    加上長條標籤(圖, 表, y軸上限)
    return 圖


def 標籤位置(比例, 全市比例, y軸上限):
    """決定白底標籤的高度，以及要放在那個高度的上面（True）還是下面（False）。

    標籤是註解，一定畫在最上層，會蓋住底下的全市菱形點（文山區 15 點實測被蓋住）。
    標籤高度：兩行字＋邊框約 44 px，圖的繪圖區約 300 px，所以約占 y 軸範圍的 15%。
    1. 平常：放在長條內部頂端。
    2. 長條太矮（放內部會蓋到 x 軸），或全市的點落在內部標籤的範圍 → 改放長條上方。
    3. 放上方時，全市的點如果剛好在長條頂端附近 → 再往上推到點的上面。
    """
    標籤高度 = y軸上限 * 0.15
    點的半徑 = y軸上限 * 0.02  # 菱形點約 9 px，留一點空隙
    太矮 = 比例 < 標籤高度
    內部會蓋到點 = 比例 - 標籤高度 - 點的半徑 < 全市比例 < 比例 + 點的半徑
    if not 太矮 and not 內部會蓋到點:
        return 比例, False
    上方會蓋到點 = 比例 - 點的半徑 < 全市比例 < 比例 + 標籤高度 + 點的半徑
    if 上方會蓋到點:
        return 全市比例 + 點的半徑, True
    return 比例, True


def 加上長條標籤(圖, 表, y軸上限):
    """在每根長條頂端加上「比例＋快照數」，文字放在白底框裡。

    為什麼不用長條本身的文字（text）：
    - 放長條外面：數值和全市虛線很接近時會被蓋住（門檻 2 的 17、18 點實測被擋）。
    - 放長條內部：斜線花紋會穿過文字，看不清楚；而長條的文字沒辦法加底色。
    註解（annotation）可以設定底色，所以改用註解。
    位置由 標籤位置() 決定：避開 x 軸與全市的點。
    """
    for 標籤, 比例, 全市比例, 文字 in zip(表["小時標籤"], 表["空車比例"], 表["全縣市比例"], 表["長條文字"]):
        高度, 上方 = 標籤位置(比例, 全市比例, y軸上限)
        圖.add_annotation(
            x=標籤,
            y=高度,
            text=文字,
            showarrow=False,
            yanchor="bottom" if 上方 else "top",
            yshift=4 if 上方 else -4,
            bgcolor="rgba(255, 255, 255, 0.85)",
            bordercolor="#999999",
            borderwidth=1,
            borderpad=3,
            font={"color": "#000000", "size": 12},
        )


def 歷史選項正確(鄉鎮, 門檻):
    """伺服器端的清單檢查：鄉鎮要在清單裡，門檻要是 0～歷史門檻上限 的整數。

    這是參數化查詢之外的第二道防線。就算沒有這道檢查，參數化查詢也不會撈出整張表；
    加上它，不合理的值根本不會送進 DuckDB。
    """
    if 鄉鎮 not in 歷史鄉鎮們:
        return False
    # bool 在 Python 裡也算 int（True == 1），要另外排除
    if isinstance(門檻, bool) or not isinstance(門檻, int):
        return False
    return 0 <= 門檻 <= 歷史門檻上限


def 各小時快照數文字(表):
    """例如「15 點 1 個、16 點 6 個……」。各區的快照時間都一樣，用哪一區的表算都可以。"""
    片段們 = [f"{小時} 點 {n} 個" for 小時, n in zip(表["小時"], 表["快照數"])]
    return "、".join(片段們)


@solara.component
def 歷史說明():
    """分頁最上方：告訴使用者這是哪一段時間、幾個快照，而且不是即時資料。"""
    開始 = 時間文字(歷史概況["開始"])
    結束 = 時間文字(歷史概況["結束"])
    solara.Markdown("### 11/25 歷史：各小時空車比例（HW14）")
    solara.Warning(
        f"這不是即時資料，也不會自動更新。資料是 {開始}～{結束}（臺灣時間）"
        f"共 {歷史概況['快照數']} 個快照，放在 App 的程式庫裡跟著部署；要更新必須重新收集、重新部署。"
    )


@solara.component
def 歷史分頁():
    """HW14：選鄉鎮與空車門檻，用 DuckDB 參數化查詢該區各小時的空車比例。"""
    歷史說明()

    with solara.ColumnsResponsive(default=12, medium=[6, 6]):
        solara.Select("選擇行政區", values=歷史鄉鎮們, value=歷史鄉鎮)
        solara.SliderInt("空車門檻：可借車 ≤", value=歷史門檻, min=0, max=歷史門檻上限)

    # 伺服器端再檢查一次：下拉選單與滑桿只限制畫面上能選什麼，不保證送到伺服器的值一定在範圍內。
    # 不通過就不查詢，畫面顯示提示，不會出現 Python 錯誤訊息。
    if not 歷史選項正確(歷史鄉鎮.value, 歷史門檻.value):
        solara.Error("選項不正確：行政區必須是清單裡的區，空車門檻必須是 "
                     f"0～{歷史門檻上限} 的整數。請重新選擇。")
        return

    # 使用者選的鄉鎮與門檻，在 history.鄉鎮小時() 裡用 ? 傳進 SQL（參數化查詢）。
    表 = history.鄉鎮小時(歷史鄉鎮.value, 歷史門檻.value)
    表 = 加上歷史標籤(表)

    solara.Markdown(
        f"#### {歷史鄉鎮.value}：可借車 ≤ {歷史門檻.value} 算空車\n"
        "長條＝這一區，虛線＝全臺北市。長條上標的是比例與這個小時有幾個快照。"
    )
    with solara.Column(classes=["plot-box"]):
        solara.FigurePlotly(建立歷史圖(表))
        重新量寬度()

    # 資料的時間解析度：每個小時的快照數不一樣，少的那幾格只代表一兩個瞬間。
    solara.Markdown(
        f"**時間解析度**：每 10 分鐘抓一次快照，但各小時的快照數不同（{各小時快照數文字(表)}）。"
        f"淺色斜線的長條只有 {快照少的上限} 個快照，只代表那一刻，不能當成整個小時的平均。"
    )

    # 表格保留原始的站次與空車站次，比例取 4 位小數，和 HW13 notebook 的「鄉鎮 × 小時」可以逐格比對。
    顯示 = 表[["小時", "快照數", "站次", "空車站次", "空車比例", "全縣市比例"]]
    顯示 = 顯示.rename(columns={"全縣市比例": "全臺北市比例"})
    with solara.Column(classes=["table-box"]):
        solara.DataFrame(顯示)

    solara.Markdown(
        "- 資料來源：交通部 TDX 運輸資料流通服務「公共自行車即時車位資料」，HW10 自行收集的 14 個快照"
        "（2026-11-25，每 10 分鐘一次）。\n"
        "- 站點所在的行政區：HW13 notebook 用空間運算算好、匯出的站點鄉鎮對照表（App 不做空間運算）。\n"
        "- 只算正常營運的站（ServiceStatus = 1）；停止營運的 266 站次不列入。\n"
        "- 空車比例＝空車站次 ÷ 站次。站次＝站數 × 快照數，同一站在不同快照各算一次。\n"
        "- 時間已從 UTC 轉成臺灣時間（伺服器的時鐘是 UTC）。"
    )


@solara.component
def Page():
    solara.Title("YouBike 即時監控")
    solara.Markdown("# 臺北 YouBike 即時監控")
    solara.Style(手機版CSS)

    # Tabs 只顯示分頁標籤，內容放在 Tabs 外面，依「目前分頁」決定畫哪一頁。
    # 原因：ipyvuetify 3 會把放在 Tabs 裡的內容塞進標籤列（固定高度），內容被裁掉，畫面只剩標籤。
    # 用 if 判斷，也代表沒打開的分頁不會執行，不會拖慢另一頁。
    with solara.lab.Tabs(value=目前分頁):
        solara.lab.Tab("即時監控")
        solara.lab.Tab("11/25 歷史")
        solara.lab.Tab("9/29 歷史快照")
    if 目前分頁.value == 0:
        即時監控分頁()
    elif 目前分頁.value == 1:
        歷史分頁()
    else:
        歷史快照分頁()
