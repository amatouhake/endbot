"""Player-facing text in English (the source) and Japanese.

English templates are the message IDs: English output is the template itself,
so the default wording lives next to the code that uses it. Other languages
map a template to a translation with the same ``{placeholders}``.

Only text shown to players is translated. Command keywords and syntax
(``move``, ``for <ticks>``...), the server console and logs stay English.
Translations must use glyphs the Bedrock chat font has: kana, kanji, ASCII,
corner brackets and the ideographic comma/full stop. Symbols such as arrows render as boxes.
"""

from __future__ import annotations

LANGUAGES = ("en", "ja")
LANGUAGE_SETTINGS = ("auto", *LANGUAGES)
DEFAULT_LANGUAGE_SETTING = "auto"


class Text(str):
    """An English template translated when passed to :func:`tr` as a parameter."""

    __slots__ = ()


class LocalizedError(ValueError):
    """A ``ValueError`` whose English message is a template plus parameters."""

    def __init__(self, template: str, **params: object) -> None:
        super().__init__(_format(template, params, "en"))
        self.template = template
        self.params = params


def language_setting(value: object) -> str:
    """Validate the ``[ui] language`` plugin setting."""
    if value is None:
        return DEFAULT_LANGUAGE_SETTING
    setting = str(value).strip().lower()
    if setting not in LANGUAGE_SETTINGS:
        raise ValueError(f"[ui] language must be one of {', '.join(LANGUAGE_SETTINGS)}")
    return setting


def resolve_language(setting: str, locale: object = None) -> str:
    """The language for one player: a fixed setting, or ``auto`` from the client locale."""
    if setting != "auto":
        return setting
    code = str(locale or "").replace("-", "_").split("_")[0].lower()
    return code if code in LANGUAGES else "en"


def tr(language: str, template: str, **params: object) -> str:
    """Translate ``template`` and fill its placeholders; :class:`Text` values are translated too."""
    return _format(CATALOGS.get(language, {}).get(template, template), params, language)


def localize_error(error: BaseException, language: str) -> str:
    """Player-facing text for an error; unknown messages (e.g. runtime ones) stay as they are."""
    if isinstance(error, LocalizedError):
        return tr(language, error.template, **error.params)
    return tr(language, str(error))


def _format(text: str, params: dict[str, object], language: str) -> str:
    if not params:
        return text
    return text.format(
        **{key: tr(language, value) if isinstance(value, Text) else value for key, value in params.items()}
    )


JA: dict[str, str] = {
    "show what is in a container": "コンテナの中身を表示する",
    "Opens the container as a player does, lists it and closes it. No argument is what the Bot looks at.":
        "プレイヤーと同じようにコンテナを開き、中身を表示して閉じます。省略すると Bot が見ているコンテナです。",
    (
        "Chests, ender chests, barrels, shulker boxes, hoppers, dispensers, droppers, furnaces, blast furnaces, "
        "smokers and brewing stands within 6 blocks."
    ): (
        "6ブロック以内のチェスト、エンダーチェスト、樽、シュルカーボックス、ホッパー、ディスペンサー、ドロッパー、"
        "かまど、溶鉱炉、燻製器、醸造台が対象です。"
    ),
    "Opening one stops movement, mining and repeated actions. A sneaking Bot cannot open one.":
        "開くと移動、採掘、繰り返しの操作は止まります。スニーク中の Bot は開けません。",
    "take items out of a container": "コンテナからアイテムを取り出す",
    "<container> is <x> <y> <z> or <block type> [within <area>]; without it, what the Bot looks at.":
        "<container> は <x> <y> <z> または <block type> [within <area>] です。省略すると Bot が見ているコンテナです。",
    "Slots are numbered from 1, as container lists them. The reply says what really moved.":
        "スロットは container の表示どおり1から数えます。返答は実際に動いた個数です。",
    "It takes what is there and what fits; taking nothing is an error.":
        "あるだけ、入るだけ取り出します。一つも取れなければエラーです。",
    "put items into a container": "コンテナにアイテムを入れる",
    "Slots are 1-36, as for inventory. all includes the hotbar; armor and the offhand stay.":
        "スロットは inventory と同じ1-36です。all はホットバーも含みます。防具とオフハンドは残します。",
    "The reply says what really moved; putting nothing is an error.":
        "返答は実際に動いた個数です。一つも入らなければエラーです。",
    "Use container [<x> <y> <z>|<block type> [within <area>] [except <area>]]":
        "container [<x> <y> <z>|<block type> [within <area>] [except <area>]] を使用してください",
    "Use take <item>|<slot>|all [count] [from <x> <y> <z>|<block type> [within <area>]]":
        "take <item>|<slot>|all [count] [from <x> <y> <z>|<block type> [within <area>]] を使用してください",
    "Use put <item>|<slot>|all [count] [into <x> <y> <z>|<block type> [within <area>]] [fuel|input]":
        "put <item>|<slot>|all [count] [into <x> <y> <z>|<block type> [within <area>]] [fuel|input] を使用してください",
    "An area needs a container's block type": "範囲はコンテナの種類と一緒に指定してください",
    "{operation} slots are 1 to {last}": "{operation} のスロットは1から{last}です",
    "Invalid item identifier": "アイテムIDが正しくありません",
    "all does not accept a count": "all に個数は指定できません",
    "The Bot is not looking at a container": "Bot はコンテナを見ていません",
    "Not a container Bots can use": "Bot が使えるコンテナではありません",
    "Bot is using a container": "Bot はコンテナを使用中です",
    "Bot is sneaking; sneak off opens containers": "Bot はスニーク中です。sneak off にするとコンテナを開けます",
    "Bot is riding; dismount before walking": "Bot は乗車中です。歩く前に降りてください",
    "Bot is sneaking; sneak off before walking": "Bot はスニーク中です。歩く前にスニークを止めてください",
    "The container did not open": "コンテナが開きませんでした",
    "put all is not meaningful in this container": "このコンテナに put all は使えません",
    "This container has no fuel slot": "このコンテナに燃料スロットはありません",
    "This container has no input slot": "このコンテナに入力スロットはありません",
    "The item is not a fuel": "そのアイテムは燃料ではありません",
    "The item does not smelt in this block": "そのアイテムはこのブロックで精錬できません",
    "The item neither smelts in this block nor burns as fuel": (
        "そのアイテムはこのブロックで精錬できず、燃料にもなりません"
    ),
    "Only blaze_powder can go into brewing stand fuel": "醸造台の燃料に入れられるのは blaze_powder だけです",
    "In a furnace, blast furnace or smoker, all is only output; in a brewing stand, only the bottles.":
        "かまど、溶鉱炉、燻製器では all は出力だけ、醸造台ではボトルだけです。",
    (
        "Furnaces, blast furnaces, smokers and brewing stands route items by slot; in a furnace, blast "
        "furnace or smoker, fuel or input is the last word and forces that slot."
    ): (
        "かまど、溶鉱炉、燻製器、醸造台ではアイテムに合うスロットに入ります。"
        "かまど、溶鉱炉、燻製器では末尾の fuel か input でそのスロットに固定します。"
    ),
    "{block} at {position}: {items}": "{position} の {block}: {items}",
    "{block} at {position} is empty": "{position} の {block} は空です",
    "Nothing moved: {reason}": "何も動きませんでした: {reason}",
    "there are no such items": "該当するアイテムがありません",
    "the server refused the items": "サーバーが受け付けませんでした",
    "there are no more": "残りがありません",
    "it took too long": "時間がかかりすぎました",
    "the visit ended early": "途中で終わりました",
    "the server refused the rest": "残りはサーバーが受け付けませんでした",
    "the inventory is full": "持ち物がいっぱいです",
    "the container is full": "コンテナがいっぱいです",
    "its slot is full or holds another item": "入れる先のスロットがいっぱいか、別のアイテムが入っています",
    "took {items} from {block}": "{block} から {items} を取り出しました",
    "put {items} into {block}": "{block} に {items} を入れました",
    "({reason})": "({reason})",
    "(asked for {asked}; {reason})": "(指定は {asked} 個、{reason})",
    "Containers...": "コンテナ...",
    "show how an item can be crafted or smelted": "アイテムの作り方を表示する",
    "Lists the server's usable crafting recipes and its furnace, blast furnace and smoker recipes.":
        "サーバーの使えるクラフトレシピと、かまど、溶鉱炉、燻製器のレシピを一覧表示します。",
    "(table) means the recipe does not fit the Bot's own 2x2 grid and needs a crafting table.":
        "(table) は Bot 自身の 2x2 に入らず、作業台が必要なレシピです。",
    "Read-only: nothing is crafted, moved or smelted.":
        "読み取り専用です。クラフト、移動、精錬はしません。",
    "Use recipe <item>": "recipe <item> を使用してください",
    "{item}: {ingredients}{table} -> {makes}": "{item}: {ingredients}{table} -> {makes}",
    " (table)": " (作業台)",
    "smelt {input} in {block} -> {makes} {item}": "{input} を {block} で精錬 -> {item} {makes} 個",
    "{item}: no recipe": "{item}: レシピはありません",
    "Recipe...": "レシピ...",
    "craft items from the Bot's inventory": "Bot の持ち物からアイテムをクラフトする",
    "Without at, the Bot crafts in its own 2x2 grid; 3x3 recipes need at and a crafting table within 6 blocks.":
        "at を省くと Bot 自身の 2x2 で作ります。3x3 のレシピは at で6ブロック以内の作業台を指定します。",
    "count is how many items to make, rounded up to whole crafts; without it, one craft.":
        "count は作る個数で、1回分に満たない分は切り上げます。省略すると1回分です。",
    "Any planks or logs a recipe takes are chosen from the inventory. The reply says what was made.":
        "どの木材でもよい材料は持ち物から選びます。返答は実際に作れた個数です。",
    "Use craft <item> [count] [with <item>] [at <x> <y> <z>|crafting_table [within <area>]]":
        "craft <item> [count] [with <item>] [at <x> <y> <z>|crafting_table [within <area>]] を使用してください",
    "An area needs a crafting table's block type": "範囲は crafting_table と一緒に指定してください",
    "{block} is not a crafting table": "{block} は作業台ではありません",
    "Not a crafting table": "作業台ではありません",
    "The inventory did not open": "持ち物の画面が開きませんでした",
    "The crafting table did not open": "作業台が開きませんでした",
    "The server did not send the inventory": "サーバーが持ち物を送ってきませんでした",
    "The server has not sent its recipes": "サーバーからレシピがまだ届いていません",
    "The Bot moved away from the crafting table": "Bot が作業台から離れました",
    "with names an ingredient to use: craft stick 4 with birch_planks takes no other planks.":
        "with で使う材料を指定します。craft stick 4 with birch_planks は、ほかの板材を使いません。",
    "Ingredient to use (optional)": "使う材料 (省略可)",
    "No crafting recipe makes {item} with {ingredient}": "{ingredient} を使って {item} を作るレシピはありません",
    "No crafting recipe makes {item}": "{item} を作るクラフトのレシピはありません",
    "{item} needs a crafting table: add at crafting_table":
        "{item} には作業台が必要です。at crafting_table を付けてください",
    "Not enough ingredients for {item}: one craft takes {needs}": "{item} の材料が足りません。1回に {needs} が必要です",
    "any {item}": "任意の {item}",
    "Nothing was crafted: {reason}": "何も作れませんでした: {reason}",
    "the ingredients ran out": "材料がなくなりました",
    "Some ingredients could not go back into the inventory": "材料の一部をインベントリに戻せませんでした",
    "crafted {item} x{count}": "{item} を {count} 個作りました",
    "Craft...": "クラフト (craft)...",
    "Crafting table (crafting_table or x y z; blank = the Bot's own 2x2 grid)":
        "作業台 (crafting_table か x y z、空欄は Bot 自身の 2x2)",
    "BDS opens the container as for a player, and the reply says what moved.":
        "プレイヤーと同じように開きます。返答は実際に動いた個数です。",
    "Look inside...": "中身を見る (container)...",
    "Take items...": "取り出す (take)...",
    "Put items in...": "入れる (put)...",
    "Container (block type or x y z; blank = what the Bot looks at)":
        "コンテナ (ブロックの種類か x y z、空欄は Bot が見ているもの)",
    "Item identifier, slot or all": "アイテムID、スロット番号、または all",
    "Count (optional)": "個数 (省略可)",
    "Put into the fuel slot": "燃料スロットに入れる",
    "exchange two inventory stacks": "持ち物の二つのスタックを交換する",
    "Slots are 1-36. An empty side is a move; equipment is excluded. BDS validates the request.":
        "スロットは1-36です。片方が空なら移動します。装備は対象外です。BDS が要求を検証します。",
    "select an item by exact identifier": "アイテムIDの完全一致で手に持つ",
    "Selects the lowest matching hotbar slot, or swaps the lowest main stack into the selected hotbar slot.":
        "一致する最小番号のホットバースロットを選びます。なければメインの最小番号から選択中のスロットへ交換します。",
    "Item IDs accept minecraft: or no prefix. Replies describe the request; BDS validates it.":
        "アイテムIDの minecraft: は省略できます。返答は要求内容です。BDS が検証します。",
    "Use swap <a> <b>": "swap <a> <b> を使用してください",
    "{name} is a reserved name; choose another name": "{name} は予約された名前です。別の名前にしてください",
    "{name} is a reserved name; rename this Bot": "{name} は予約された名前です。この Bot の名前を変更してください",
    "(reserved name; rename it)": "(予約名のため名前を変更してください)",
    "Use hold <item>": "hold <item> を使用してください",
    "Inventory slots must be from 1 to 36": "持ち物のスロットは1から36で指定してください",
    "Swap requires two different slots": "swap には異なる二つのスロットを指定してください",
    "Both inventory slots are empty": "両方のスロットが空です",
    "Invalid hold item identifier": "手に持つアイテムのIDが正しくありません",
    "Item {item} was not found": "アイテム {item} が見つかりません",
    "swap {a} {b} requested": "swap {a} {b} を要求しました",
    "hold {item}: selected hotbar {slot} requested": "hold {item}: ホットバー {slot} の選択を要求しました",
    "hold {item}: moved slot {source} to hotbar {slot} requested":
        "hold {item}: スロット {source} からホットバー {slot} への移動を要求しました",
    "best holds the cheapest item that breaks the block in sight (or the block type) about as fast as any.":
        "best は、見ているブロック (または指定したブロックの種類) をほぼ最速で壊せるアイテムのうち、"
        "いちばん安いものを持ちます。",
    "spare never wears a tool below that many uses left. Blocks Endbot does not know keep the held item.":
        "spare を付けると、壊した後の残りの耐久値がその回数を下回る道具は使いません。"
        "Endbot が知らないブロックでは持ち替えません。",
    "tool best holds the best item for each block first, as hold best does; tool <item> holds that item.":
        "tool best を付けると、ブロックごとに hold best と同じ選び方で持ち替えてから壊します。"
        "tool <item> はそのアイテムを持ちます。",
    "spare keeps worn tools, with either. Only tool best takes with silk_touch or with fortune.":
        "どちらも spare で傷んだ道具を残せます。with silk_touch と with fortune は tool best にだけ付けられます。",
    "with silk_touch or with fortune narrows best to that enchantment; fortune takes the highest level first.":
        "with silk_touch または with fortune を付けると、best はそのエンチャントの付いた道具だけを選びます。"
        "fortune ではいちばん高いレベルを先に選びます。",
    "Every {item} would drop below {spare} uses left": "どの {item} も残り耐久が {spare} を下回ります",
    "nothing with {enchantment} to hold": "{enchantment} の付いた持てる道具がありません",
    " with {enchantment}": " with {enchantment}",
    "{item} ({enchantment} {level})": "{item} ({enchantment} レベル {level})",
    "Use hold best [for <block type>] [spare <uses>] [with silk_touch|fortune]":
        "hold best [for <ブロックの種類>] [spare <回数>] [with silk_touch|fortune] を使用してください",
    "with silk_touch|fortune is allowed only with hold best or destroy ... tool best":
        "with silk_touch|fortune は hold best または destroy ... tool best にだけ付けられます",
    "Use destroy ... tool best|<item> [spare <uses>]": "destroy ... tool best|<item> [spare <回数>] を使用してください",
    "spare keeps worn tools only with tool; use destroy ... tool best spare <uses>":
        "spare は tool と一緒に使います。destroy ... tool best spare <回数> を使用してください",
    "destroy stop ends mining; tool goes with a destroy that breaks blocks":
        "destroy stop は採掘を止めます。tool はブロックを壊す destroy に付けてください",
    "No block in sight; use hold best for <block type>":
        "見ている先にブロックがありません。hold best for <ブロックの種類> を使用してください",
    "No item to hold for {block}: every tool would drop below {spare} uses left and the hotbar is full":
        "{block} 用に持てるアイテムがありません。どの道具も残り耐久が {spare} を下回り、ホットバーに空きがありません",
    "hold best: no break data for {block}; kept the held item":
        "hold best: {block} の壊し方のデータがないため、持っているアイテムのままにしました",
    "hold best for {block}: {item} in hotbar {slot} is already held (about {ticks} ticks)":
        "hold best for {block}: ホットバー {slot} の {item} をすでに持っています (約 {ticks} ティック)",
    "hold best for {block}: selected {item} in hotbar {slot} (about {ticks} ticks)":
        "hold best for {block}: ホットバー {slot} の {item} を選びました (約 {ticks} ティック)",
    "hold best for {block}: moved {item} from slot {source} to hotbar {slot} (about {ticks} ticks)":
        "hold best for {block}: スロット {source} の {item} をホットバー {slot} に移しました (約 {ticks} ティック)",
    "; nothing in the inventory makes it drop": "。持ち物のどれで壊しても何も落ちません",
    "empty hand": "素手",
    "Hold item...": "アイテムを手に持つ (hold)...",
    "Swap slots...": "スロットを交換する (swap)...",
    "First slot (1-36)": "一つ目のスロット (1-36)",
    "Second slot (1-36)": "二つ目のスロット (1-36)",
    "request drops from inventory and equipment": "持ち物と装備を落とすよう要求する",
    "drop drops one selected item; stack drops the selected stack; a slot drops its whole stack.":
        "drop は選択中の1個、stack は選択中のスタック、スロット指定はそのスタック全体を落とすよう要求します。",
    "Slots: 1-36, offhand, head, chest, legs, feet. Item IDs accept minecraft: or no prefix.":
        "スロット: 1-36、offhand、head、chest、legs、feet。アイテムIDの minecraft: は省略できます。",
    "An item without count drops every matching stack; count takes up to that many, lowest slots first.":
        "個数を省略すると一致する全スタック、指定すると小さいスロット番号からその個数まで要求します。",
    "drop all immediately requests every inventory and equipment stack. BDS validates every request.":
        "drop all は持ち物と装備の全スタックを即座に要求します。BDS が各要求を検証します。",
    "Use drop [stack|all|<slot>|<item> [count]]": "drop [stack|all|<slot>|<item> [count]] を使用してください",
    "A slot or all does not accept a count": "スロット、stack、all に個数は指定できません",
    "Invalid drop item identifier": "落とすアイテムのIDが正しくありません",
    "Drop count must be an integer from 1 to 10455": "落とす個数は1から10455の整数で指定してください",
    "Invalid drop selector": "落とす対象の指定が正しくありません",
    "Invalid drop stack flag": "スタック指定が正しくありません",
    "Unknown drop item": "落とすアイテムが不明です",
    "drop all requested for {slots} slots": "{slots} スロットの drop all を要求しました",
    "drop {item} x{count} requested (asked for {asked})": "{item} x{count} を落とすよう要求しました (指定個数 {asked})",
    "drop {item} x{count} requested from {slots} slots":
        "{slots} スロットから {item} x{count} を落とすよう要求しました",
    "drop slot {slot} requested; slot is empty": "スロット {slot} を落とすよう要求しました。スロットは空です",
    "drop slot {slot} {item} x{count} requested": "スロット {slot} の {item} x{count} を落とすよう要求しました",
    "BDS validates each drop request.": "BDS が落とす要求を検証します。",
    "Selected one / stack...": "選択中の1個またはスタック...",
    "A slot...": "スロットを指定...",
    "An item...": "アイテムを指定...",
    "Inventory slot (whole stack)": "持ち物スロット (スタック全体)",
    "Item identifier": "アイテムID",
    "Count (blank = every matching stack)": "個数 (空欄で一致する全スタック)",
    "Enter one item identifier": "アイテムIDを1つ入力してください",
    "Drop all...": "すべて落とす...",
    "Drop all": "すべて落とす",
    "Request every inventory and equipment stack to be dropped?": "持ち物と装備の全スタックを落とすよう要求しますか?",
    "Pick a Bot or group. (/bot help lists commands)": "Bot またはグループを選んでください。(/bot help でコマンド一覧)",
    "Back to group operations": "グループの操作へ戻る",
    "Back to group management": "グループの管理へ戻る",
    "Group management...": "グループ管理...",
    "Members {count}, online {online}": "メンバー {count} 体、オンライン {online} 体",
    "Members {count} - page {page}/{pages}. Open a member for individual operations.":
        "メンバー {count} 体 - {page}/{pages} ページ。各メンバーを開くと単体操作ができます。",
    "Spawn at...": "場所を指定して出す (spawn at)...",
    "Status": "状態を表示",
    "List inventory": "持ち物を表示",
    "inventory: {items}": "持ち物: {items}",
    "inventory is empty": "持ち物は空です",
    "show non-empty inventory and equipment slots": "持ち物と装備の空でないスロットを表示",
    "Slots are hotbar 1-9, main 10-36, offhand, head, chest, legs and feet.":
        "スロットはホットバー 1-9、持ち物 10-36、オフハンド、頭、胴、脚、足です。",
    "offhand": "オフハンド",
    "head": "頭",
    "chest": "胴",
    "legs": "脚",
    "feet": "足",
    "Profile...": "プロファイル...",
    "profile": "プロファイル",
    "Rename...": "名前を変更...",
    "Rename": "名前を変更",
    "New Bot name": "新しい Bot の名前",
    "Forget...": "登録を削除...",
    "Forget": "登録を削除",
    "Forget {name}? Requires an offline Bot. Its world player data stays intact.":
        "{name} の登録を削除しますか? オフラインの Bot が対象です。ワールド内のプレイヤーデータは残ります。",
    "Interact...": "操作 (interact)...",
    "List nearby entities": "近くのエンティティを一覧表示",
    "Interact with entity...": "エンティティを操作...",
    "Dismount": "降りる",
    "Entity type, nearest or id (from the list)": "エンティティの種類、nearest、または一覧の id",
    "Enter one entity type, nearest or id": "エンティティの種類、nearest、id のどれかを1つ入力してください",
    "Interact": "操作",
    "Chunk radius (per Bot)": "チャンク半径 (各 Bot に適用)",
    "Bot and Group operation menus share the same controls; Group management uses /botgroup.":
        "Bot とグループの操作メニューは共通です。グループの管理は /botgroup を使います。",
    # Shared groups and bounded operation results.
    "+ New group...": "+ グループを作成...",
    ", other {count}": ", ほか {count} 件",
    ", unknown {count}": ", 受付不明 {count}",
    "Add": "追加",
    "Add a member to {name}": "{name} に Bot を追加",
    "Add member...": "メンバーを追加...",
    "Back to group": "グループへ戻る",
    "Back to groups": "グループ一覧へ戻る",
    "Bot": "Bot",
    "Bot identity changed": "Bot の識別情報が変更された",
    "Create": "作成",
    "Create a group": "グループを作成",
    "Delete {name}": "{name} を削除",
    "Delete group...": "グループを削除...",
    "Delete {name}? Its Bots stay registered.": "{name} を削除しますか? Bot 自体の登録は残ります。",
    "Endbot: groups": "Endbot: グループ",
    "Group operations...": "グループを一括操作...",
    "Group reference (#name)": "グループ指定 (#名前)",
    "Member": "メンバー",
    "Next page": "次のページ",
    "Previous page": "前のページ",
    "Operations apply to every current member. Limits apply per Bot.":
        "現在の全メンバーが対象です。回数や個数の制限は各 Bot に適用します。",
    "Pick a group.": "グループを選んでください。",
    "Reasons: {reasons}": "理由: {reasons}",
    "Recent operation result...": "直近の操作結果...",
    "Remove": "外す",
    "Remove a member from {name}": "{name} から Bot を外す",
    "Newer result": "新しい結果",
    "Older result": "一つ前の結果",
    "Remove member...": "メンバーを外す...",
    "acceptance unknown": "受付不明",
    "not permitted": "許可されていない操作",
    "Group name {name} is not available": "グループ名 {name} は使えません",
    "Bot {name} is private to {owner}": "Bot {name} は {owner} の非公開 Bot です",
    "Only {owner} or the console can {operation} Bot {name}":
        "Bot {name} を {operation} できるのは {owner} とコンソールだけです",
    "Only {owner} or the console can change the visibility of Bot {name}":
        "Bot {name} の公開範囲を変えられるのは {owner} とコンソールだけです",
    "Bot {name} has no owner; the console can assign one with /bot {name} owner <GamerTag>":
        "Bot {name} には持ち主がいません。コンソールから /bot {name} owner <GamerTag> で持ち主を割り当ててください",
    "Bot {name} is now {visibility}": "Bot {name} を{visibility}にしました",
    "Bot {name} now belongs to {owner}": "Bot {name} の持ち主は {owner} になりました",
    "Only the console can change owners": "持ち主を変更できるのはコンソールだけです",
    "yours ({visibility})": "自分のもの ({visibility})",
    "owner {owner} ({visibility})": "持ち主 {owner} ({visibility})",
    "no owner ({visibility})": "持ち主なし ({visibility})",
    "Group: {ownership}": "グループ: {ownership}",
    "{gamertag} is not a known player; they must have joined or be a controller":
        "{gamertag} は不明なプレイヤーです。参加したことがあるか、コントローラーである必要があります",
    "Ownership is unavailable; see the server log":
        "持ち主の情報を利用できません。サーバーログを確認してください",
    "Group {name} has no owner; the console can assign one with /botgroup owner #{name} <GamerTag>":
        "グループ {name} には持ち主がいません。"
        "コンソールから /botgroup owner #{name} <GamerTag> で持ち主を割り当ててください",
    "Only {owner} or the console can change the visibility of Group {name}":
        "グループ {name} の公開範囲を変えられるのは {owner} とコンソールだけです",
    "Only {owner} or the console can delete Group {name}":
        "グループ {name} を削除できるのは {owner} とコンソールだけです",
    "Only {owner} or the console can remove a Bot that is not yours from Group {name}":
        "グループ {name} から自分のものではない Bot を外せるのは {owner} とコンソールだけです",
    "Only {owner} or the console can remove the last member of Group {name}":
        "グループ {name} の最後のメンバーを外せるのは {owner} とコンソールだけです",
    "Group {name} is now {visibility}": "グループ {name} を{visibility}にしました",
    "Group {name} now belongs to {owner}": "グループ {name} の持ち主は {owner} になりました",
    "accepted": "受付",
    "not run": "未実行",
    "missing": "プロファイルなし",
    "count <blocks> (optional; per Bot)": "count <blocks> (任意、各 Bot あたりのブロック数)",
    "count <n> (optional; per Bot)": "count <n> (任意、各 Bot あたりの回数)",
    "missing Bot profile": "Bot プロファイルなし",
    "not enough items": "アイテムが足りない",
    "other errors": "その他のエラー",
    "permission revoked or plugin stopped": "権限取消またはプラグイン停止",
    "runtime unavailable": "runtime と通信できない",
    "{operation}: accepted {accepted}, failed {failed}, not run {skipped}":
        "{operation}: 受付 {accepted}, 失敗 {failed}, 未実行 {skipped}",
    "{reason} {count}": "{reason} {count}",
    "{target} {operation} - history {history}/{total} (1 = latest)":
        "{target} {operation} - 履歴 {history}/{total} (1 = 最新)",
    "Result history must be between 1 and {count} (1 = latest)":
        "結果の履歴は 1 から {count} の範囲で指定してください (1 = 最新)",
    "Result history must be a positive integer (1 = latest)":
        "結果の履歴は 1 以上の整数で指定してください (1 = 最新)",
    "No recent group result for this controller (results reset on restart)":
        "この実行者の直近のグループ操作結果はありません (再起動すると結果は消去されます)",
    "Group changed while the menu was open; reopen the menu":
        "メニュー表示中にグループが変更されました。メニューを開き直してください",
    "Bot changed while the menu was open; reopen the menu":
        "メニュー表示中に Bot が変更されました。メニューを開き直してください",
    "Result is no longer retained; reopen the result history": "結果の保持期限が切れました。履歴を開き直してください",
    "Page must be a positive integer": "ページは 1 以上の整数で指定してください",
    "Group member page is out of range": "メンバー一覧のページが範囲外です",
    "Group syntax: #group (for example #miners)": "グループは #group の形式で指定してください (例: #miners)",
    "Group names must start with a letter/underscore and contain 1-16 letters, digits or underscores":
        "グループ名は英字かアンダースコアで始まる 1-16 文字の英数字・アンダースコアにしてください",
    "Group {name} does not exist": "グループ {name} はありません",
    "Group {name} already exists": "グループ {name} はすでにあります",
    "Bot is already a group member": "この Bot はすでにグループのメンバーです",
    "Bot is not a group member": "この Bot はグループのメンバーではありません",
    "Group target syntax: #group or #group[1] (one-based)":
        "グループは #group または #group[1] (1 から数える) の形式で指定してください",
    "{target}: member index is out of range": "{target}: メンバー番号が範囲外です",
    "Bot {name} does not exist; add an existing profile": "Bot {name} はありません。登録済みの Bot を追加してください",
    "{operation} requires one Bot; use #group[1] or a Bot name":
        "{operation} は 1 体の Bot が対象です。#group[1] か Bot 名を指定してください",
    "Groups require the matching updated Endbot runtime":
        "グループ機能には対応する更新済みの Endbot runtime が必要です",
    "missing Bot profile; membership retained": "Bot プロファイルなし (メンバー登録は残しています)",
    "Use /botgroup result #group [history] from the console":
        "コンソールでは /botgroup result #group [history] を使ってください",
    "Remove requires a Bot name or one indexed member of this group":
        "外すには Bot 名か、このグループの番号付きメンバーを 1 体指定してください",
    "Invalid group command; use /botgroup help":
        "グループコマンドが正しくありません。/botgroup help を参照してください",
    "Menu Bot changed; reopen the menu": "メニューの Bot が変更されました。メニューを開き直してください",
    "Group has no members": "グループにメンバーがいません",
    "Groups are unavailable because the groups file could not be loaded; see the server log":
        "グループのファイルを読み込めないため、グループ機能は使えません。サーバーのログを確認してください",
    "Groups must be stored in a regular file": "グループは通常のファイルに保存する必要があります",
    "Groups file must not be a symlink": "グループのファイルにシンボリックリンクは使えません",
    "Invalid groups file": "グループのファイルが正しくありません",
    "Invalid group entry": "グループの項目が正しくありません",
    "Duplicate group member": "グループのメンバーが重複しています",
    "Duplicate group name": "グループ名が重複しています",
    "Duplicate group identity": "グループの識別情報が重複しています",
    "Unexpected request while rendering group input result": "グループ操作の結果を表示中に想定外の要求がありました",
    "Invalid group input batch response": "グループ一括操作の応答が正しくありません",
    "no groups": "グループはありません",
    "group created": "グループを作成しました",
    "group deleted; Bots retained": "グループを削除しました。Bot の登録は残っています",
    "no members": "メンバーはいません",
    "add: {target}": "追加: {target}",
    "remove: {target}": "外しました: {target}",
    # Connection states shown in list/status/forms.
    "online": "オンライン",
    "offline": "オフライン",
    "connecting": "接続中",
    "reconnecting": "再接続中",
    "failed": "失敗",
    # Help.
    "--- Endbot help page {page} of {total}: {title} ---": "--- Endbot ヘルプ {page}/{total}: {title} ---",
    "lifecycle, status and teleport": "接続と状態、テレポート",
    "movement and actions": "移動とアクション",
    "inventory, blocks and Bot settings": "インベントリ、ブロック、Bot の設定",
    "connectivity, profiles, this help": "疎通確認、Bot 一覧、このヘルプ",
    "Next page:": "次のページ:",
    " - detail:": " - 詳細:",
    "Detail:": "詳細:",
    "(for example": "(例:",
    "Endbot help: {operation}": "Endbot ヘルプ: {operation}",
    "create or connect a Bot": "Bot を作成または接続する",
    "First spawn creates a profile and places the arriving Bot at its caller.": (
        "初めての spawn でプロファイルを作り、Bot をコマンドを出した人の場所に出します。"
    ),
    "From the server console, spawn without coordinates uses the world spawn.": (
        "サーバコンソールから座標なしで spawn すると、ワールドのスポーン地点に出ます。"
    ),
    "Spawning an offline profile reuses its identity with the new placement.": (
        "オフラインの Bot を spawn すると、同じ ID のまま新しい場所に出ます。"
    ),
    "reconnect a profile without moving it": "場所を変えずに Bot を再接続する",
    "Keeps the stored identity and lets world persistence win.": (
        "保存済みの ID を使い、位置はワールドに保存された場所になります。"
    ),
    "restart the session in place": "その場でセッションを張り直す",
    "Tears down and reconnects without changing identity or location.": "ID も場所も変えずに切断して再接続します。",
    "take a Bot offline (stays registered)": "Bot をオフラインにする (登録は残る)",
    "Cancels automatic reconnect; resume or spawn brings it back.": (
        "自動再接続も止めます。resume か spawn で戻せます。"
    ),
    "remove an offline profile registration": "オフラインの Bot の登録を削除する",
    "Requires an offline Bot; BDS player data is left alone.": (
        "Bot がオフラインのときだけ使えます。BDS のプレイヤーデータは消しません。"
    ),
    "rename a Bot, keeping its identity": "ID はそのままで Bot の名前を変える",
    "Reconnects automatically so the login name changes.": "ログイン名を変えるため自動で再接続します。",
    "make a Bot shared with every controller or private to its owner":
        "Bot をすべてのコントローラーに共有するか、持ち主だけの非公開にする",
    "Only the owner or the console can change a Bot's visibility.":
        "Bot の公開範囲を変えられるのは持ち主とコンソールだけです",
    "An unowned Bot stays shared; the console assigns its owner first.":
        "持ち主のいない Bot は共有のままです。先にコンソールが持ち主を割り当てます",
    "Use visibility shared or visibility private": "visibility shared か visibility private を指定してください",
    "reassign a Bot's owner (console only)": "Bot の持ち主を変更する (コンソールのみ)",
    "The GamerTag must be an online player or a controller.":
        "GamerTag はオンラインのプレイヤーかコントローラーである必要があります",
    "Visibility is kept, or the kind default for a Bot that had no owner.":
        "公開範囲はそのまま残ります。持ち主のいなかった Bot は既定の公開範囲になります",
    "show lifecycle state and position": "接続状態と位置を表示する",
    "Combines runtime state with the live position when spawned.": (
        "runtime の状態と、ワールドにいるときは現在の位置を表示します。"
    ),
    "Lists every input that is running: movement, actions, sprint and sneak.": (
        "動いている入力をすべて表示します。移動、アクション、sprint、sneak です。"
    ),
    "teleport a Bot": "Bot をテレポートする",
    "Uses the server teleport; never dispatches vanilla /tp.": (
        "サーバのテレポート機能を使います。バニラの /tp は実行しません。"
    ),
    "~ coordinates are relative to the command source.": "~ の座標はコマンドを出した人からの相対です。",
    "walk a Bot in a direction": "Bot を歩かせる",
    "Movement acts as held input; stop halts it. for stops it after that many ticks.": (
        "移動は押しっぱなしの入力として続き、stop で止まります。for を付けるとその tick 数で止まります。"
    ),
    "walk to a player or fixed coordinates": "プレイヤーか固定の座標まで歩く",
    "The destination is fixed when the command is accepted; goto does not follow a moving player.": (
        "行き先はコマンドを受け付けたときに決まります。動いているプレイヤーを追いかけ続けることはありません。"
    ),
    "Walking is limited to 64 blocks horizontally and 24 vertically; stop or another movement cancels it.": (
        "水平に64ブロック、垂直に24ブロックまで歩けます。stop かほかの移動で中止できます。"
    ),
    "A riding, sneaking or container-using Bot must leave that state first.": (
        "乗り物に乗っている、スニークしている、コンテナを使っている Bot は、先にその状態を終わらせてください。"
    ),
    "turn a Bot's head": "Bot の向きを変える",
    "look at turns toward world coordinates.": "look at はワールド座標の方を向きます。",
    "make a Bot jump": "Bot をジャンプさせる",
    "Omitting the mode means once, or continuous with for or count; ticks are 1-72000.": (
        "mode を省くと once、for か count があれば continuous になります。tick 数は 1-72000 です。"
    ),
    "count ends it after that many jumps.": "count はその回数だけジャンプしたら終わります。",
    "count ends it after that many hits on an entity.": "count はその回数だけエンティティに当たったら終わります。",
    "A repeated @ attack re-aims every time and waits while nothing matches.": (
        "@ への繰り返し攻撃は毎回狙い直し、該当するものがない間は待ちます。"
    ),
    "continuous and interval repeat the click with any target; for and count end it, and so does stop.": (
        "continuous と interval はどの対象でもクリックを繰り返します。for、count、stop で終わります。"
    ),
    "A repeat picks its target again for every click and waits while there is none.": (
        "繰り返しはクリックのたびに対象を選び直し、対象がない間は待ちます。"
    ),
    "A block or the crosshair is clicked at most once every 4 ticks.": (
        "ブロックと照準へのクリックは、4 tick に1回までです。"
    ),
    "for is how long the input keeps going; once cannot take it.": (
        "for は入力を続ける長さです。once には付けられません。"
    ),
    "make a Bot attack": "Bot に攻撃させる",
    "Continuous actions run every input tick; for stops them after that many ticks.": (
        "continuous は毎 tick 実行します。for を付けるとその tick 数で止まります。"
    ),
    "use the held item in air": "持っているアイテムを空中で使う",
    "use for holds use that long, counted from the first press, then releases.": (
        "use for は最初に押してからその長さだけ押し続け、離します。"
    ),
    "hold charges each press (bow, trident) and releases; for limits the repeats.": (
        "hold は押すたびにため (弓、トライデント)、離します。for で繰り返す長さを決めます。"
    ),
    "count ends it after that many presses; it needs hold or interval.": (
        "count は、その回数だけ押したら終わります。hold か interval が必要です。"
    ),
    "With an empty hand it is a safe no-op; blocks need interact.": (
        "手が空なら何も起きません。ブロックへの操作は interact を使います。"
    ),
    "toggle sprinting": "スプリントを切り替える",
    "toggle sneaking": "スニークを切り替える",
    "Emits Bedrock start/stop transitions plus held state.": ("Bedrock の開始と終了の操作を送り、状態を保ちます。"),
    "show or select the hotbar slot": "ホットバーのスロットを表示または選択する",
    "Slots use human-facing 1-9 numbering through Bedrock equipment.": (
        "スロットは画面と同じ 1-9 の番号で、Bedrock の装備変更として送ります。"
    ),
    "show or set the Bot chunk radius": "Bot のチャンク半径を表示または設定する",
    "Overrides this Bot only, persists across reconnect/restart, and applies live.": (
        "この Bot だけの設定で、再接続や再起動の後も残り、すぐに反映されます。"
    ),
    "default restores the shared runtime setting; BDS may clamp the requested range.": (
        "default で共通の runtime 設定に戻します。BDS が値を制限することがあります。"
    ),
    "list nearby entities": "近くのエンティティを一覧表示する",
    "Shows up to 10 non-player entities within 16 blocks with their id and distance.":
        "16ブロック以内のプレイヤー以外のエンティティを最大10件、id と距離つきで表示します。",
    "get off a minecart, boat or animal": "トロッコ、ボート、動物から降りる",
    "Riding Bots follow their vehicle; status shows what the Bot is riding.":
        "乗っている Bot は乗り物と一緒に動きます。何に乗っているかは status で確認できます。",
    "entities and vehicles": "エンティティと乗り物",
    "no entities nearby": "近くにエンティティはいません",
    "nearby: {entities}": "近く: {entities}",
    "interaction with {entity} @{id} requested": "{entity} @{id} への操作を要求しました",
    "dismount from {vehicle} requested": "{vehicle} から降りるよう要求しました",
    "riding {vehicle}": "{vehicle} に乗車中",
    "right-click a block or an entity": "ブロックかエンティティを右クリックする",
    "No argument right-clicks what the Bot looks at. A block type is the nearest visible one within 6 blocks.":
        "引数なしなら Bot が見ているものを右クリックします。"
        "ブロックの種類なら6ブロック以内で見えている一番近いものです。",
    "@ picks an entity within 6 blocks, turns to it and uses the held item: feed, breed, shear, name, ride.":
        "@ は6ブロック以内のエンティティを選び、その方を向いて手に持ったアイテムを使います。"
        "エサやり、繁殖、毛刈り、名付け、乗車。",
    "Without a face, the side facing the Bot. BDS decides reach and outcome; players are never targets.":
        "面を省くと Bot に向いた面です。届くかどうかと結果は BDS が決めます。プレイヤーは対象外です。",
    "@ turns to the nearest matching entity within 4.5 blocks and attacks it once; players are never targets.":
        "@ は4.5ブロック以内で一番近い該当エンティティの方を向き、1回攻撃します。プレイヤーは対象外です。",
    "A block type breaks the nearest one the Bot can see within 6 blocks.":
        "ブロックの種類を指定すると、6ブロック以内で Bot に見えている一番近いものを壊します。",
    "Entities take @: use @{id}": "エンティティには @ を付けてください: @{id}",
    "Use entity @<type|id|nearest>": "entity @<type|id|nearest> の形で指定してください",
    "Repeat {action} @<entity> with continuous, interval <ticks>, for <ticks> or count <n>":
        "{action} @<entity> の繰り返しには continuous、interval <ticks>、for <ticks>、count <n> を使います",
    "Repeat interact with continuous, interval <ticks>, for <ticks> or count <n>":
        "interact の繰り返しには continuous、interval <ticks>、for <ticks>、count <n> を使います",
    "{action} count <n> needs continuous or interval":
        "{action} count <n> には continuous か interval が必要です",
    "use count <n> needs hold or interval": "use count <n> には hold か interval が必要です",
    "Count must be an integer from 1 to 72000": "count は 1 から 72000 の整数で指定してください",
    "Use destroy <block type> [once|continuous|stop] [for <ticks>] [count <blocks>]":
        "destroy <block type> [once|continuous|stop] [for <ticks>] [count <blocks>] の形で指定してください",
    " up to {count} times": " (最大 {count} 回)",
    "Unknown block type: {block}": "不明なブロックの種類です: {block}",
    "No {block} in sight within {reach} blocks": "{reach}ブロック以内に見えている {block} はありません",
    "destroy breaks blocks; use attack @<entity>":
        "destroy はブロックを壊します。エンティティには attack @<entity> を使ってください",
    "attack on {entity} @{id} requested": "{entity} @{id} への攻撃を要求しました",
    "show one nearby entity in detail": "近くのエンティティ1体の詳細を表示する",
    "Position, distance, health and name tag of the nearest match within 16 blocks; players are excluded.":
        "16ブロック以内で一番近い該当エンティティの位置、距離、体力、名前を表示します。プレイヤーは対象外です。",
    "No matching entity within 16 blocks": "16ブロック以内に該当するエンティティがいません",
    "named {name}": "名前 {name}",
    "empty": "空",
    "Entity details...": "エンティティの詳細...",
    "show the block or entity the Bot is looking at": "Bot が見ているブロックかエンティティを表示する",
    "Within 6 blocks of the Bot's eyes; the nearer of a block and a non-player entity.":
        "Bot の目から6ブロック以内で、近い方のブロックかプレイヤー以外のエンティティを表示します。",
    "show one block's type and states": "1つのブロックの種類と状態を表示する",
    "~ is relative to the Bot. Any loaded position can be read.":
        "~ は Bot からの相対位置です。読み込まれた位置なら調べられます。",
    "find the nearest exposed blocks of a type": "見えている指定の種類のブロックを近い順に探す",
    "Only blocks with a face open to air, liquid, plants, leaves, glass, ice or a partial shape such as a "
    "slab or fence count, as a player could see them.":
        "空気、液体、植物、葉、ガラス、氷、ハーフブロックなどの部分形状に面したブロックだけを数えます。"
        "プレイヤーに見えるものだけです。",
    "Without within, a sphere of 8 around the Bot; limit defaults to 10; results are nearest the Bot first.":
        "within がなければ Bot から半径8の球を探します。件数の既定は10で、Bot に近い順に表示します。",
    "An area never reaches past 16 blocks from the Bot; see /bot help area.":
        "範囲を指定しても Bot から16ブロックより先は探しません。/bot help area を参照してください。",
    "looking around, entities and vehicles": "周囲の確認、エンティティと乗り物",
    "looking at {block} at {position} face {face} ({distance}m)":
        "{position} の {block} の面 {face} を見ています ({distance}m)",
    "looking at {entity} @{id} ({distance}m)": "{entity} @{id} を見ています ({distance}m)",
    "looking at nothing within 6 blocks": "6ブロック以内に見ているものはありません",
    "block at {position}: {block}": "{position} のブロック: {block}",
    "in reach": "届く",
    "out of reach": "届かない",
    "not a target": "対象外",
    "blocked": "さえぎられている",
    "blocked by {block} at {position}": "{position} の {block} にさえぎられている",
    "{block}: {positions}": "{block}: {positions}",
    "no exposed {block} within {radius} blocks": "{radius}ブロック以内に見えている {block} はありません",
    "Use block <x> <y> <z>": "block <x> <y> <z> の形で指定してください",
    "Use blocks <type> [limit <1-64>] [within <area>] [except <area>]":
        "blocks <type> [limit <1-64>] [within <area>] [except <area>] の形で指定してください",
    "blocks radius and at were replaced by areas: use blocks <type> within <r> [of <x> <y> <z>]":
        "blocks の radius と at は範囲指定に変わりました。blocks <type> within <r> [of <x> <y> <z>] を使ってください",
    "no exposed {block} in the area": "範囲内に見えている {block} はありません",
    "An area applies to a block type (blocks, destroy and interact <type>) or to destroy continuous":
        "範囲を指定できるのはブロックの種類 (blocks、destroy と interact <type>) か destroy continuous だけです",
    "{clause} takes an area: <x> <y> <z>, <x1> <y1> <z1> <x2> <y2> <z2>, <r> or <r> of <x> <y> <z>":
        "{clause} には範囲を指定してください: <x> <y> <z>、<x1> <y1> <z1> <x2> <y2> <z2>、<r>、<r> of <x> <y> <z>",
    "Area values must be within the world (at most 30000000 from 0)":
        "範囲の値はワールド内 (0 から 30000000 以内) で指定してください",
    "An area radius is a plain number, not a ~ coordinate": "範囲の半径は ~ ではなく数値で指定してください",
    "An area radius must be greater than 0": "範囲の半径は 0 より大きくしてください",
    "An area may be at most a radius-{radius} sphere ({cells} blocks)":
        "範囲は最大で半径{radius}の球 ({cells}ブロック) までです",
    "within can be given once": "within は1回だけ指定できます",
    "except can be given once; scripts chain area:minus()":
        "except は1回だけ指定できます。スクリプトでは area:minus() をつなげられます",
    "Unknown area shape '{shape}'": "不明な範囲の形 '{shape}'",
    "An area must be built with area.cell, area.box or area.sphere":
        "範囲は area.cell、area.box、area.sphere で作ってください",
    "Invalid area": "範囲が正しくありません",
    "Invalid area coordinate": "範囲の座標が正しくありません",
    "Invalid area radius": "範囲の半径が正しくありません",
    "narrow blocks, destroy and interact to an area": "blocks、destroy、interact の対象を範囲で絞る",
    "within <area> keeps only blocks inside it; except <area> leaves out blocks inside it.":
        "within <area> は範囲内のブロックだけを対象にし、except <area> は範囲内のブロックを対象から外します。",
    "<x> <y> <z>: one block.": "<x> <y> <z>: 1ブロック。",
    "<x1> <y1> <z1> <x2> <y2> <z2>: a box, corners included, as for /fill.":
        "<x1> <y1> <z1> <x2> <y2> <z2>: 直方体。/fill と同じく角を含みます。",
    "<r>: a sphere of radius r around the Bot.": "<r>: Bot を中心とする半径 r の球。",
    "<r> of <x> <y> <z>: a sphere of radius r around a point.": "<r> of <x> <y> <z>: その地点を中心とする半径 r の球。",
    "~ is relative to the Bot when the command is accepted; a continuous loop keeps its area as it moves.":
        "~ はコマンドを受け付けた時点の Bot からの相対位置です。連続破壊は Bot が動いても同じ範囲を使います。",
    "An area only narrows: reach and sight stay the same. It holds at most a radius-16 sphere.":
        "範囲は対象を絞るだけで、届く距離や見える範囲は変わりません。大きさは最大で半径16の球までです。",
    "Used by blocks, destroy <type>, destroy continuous and interact <type>; one except per command.":
        "blocks、destroy <type>、destroy continuous、interact <type> で使えます。except は1コマンドに1回です。",
    "Example: destroy acacia_log within 6 except ~ ~-1 ~ count 20":
        "例: destroy acacia_log within 6 except ~ ~-1 ~ count 20",
    "within and except narrow which blocks of the type count; see /bot help area.":
        "within と except で対象にするブロックを絞れます。/bot help area を参照してください。",
    "within and except narrow a block type or a continuous loop; see /bot help area.":
        "within と except でブロックの種類や連続破壊の対象を絞れます。/bot help area を参照してください。",
    "Invalid block type": "ブロックの種類が正しくありません",
    "{clause} must be an integer from {low} to {high}": "{clause} は {low} から {high} の整数で指定してください",
    "Look around...": "周囲を確認...",
    "look around": "周囲の確認",
    "Looking at": "見ているもの",
    "Block info...": "ブロックを調べる...",
    "Find blocks...": "ブロックを探す...",
    "Enter one block type": "ブロックの種類を1つ入力してください",
    "Block type": "ブロックの種類",
    "Scan radius": "探索半径",
    "x y z (optional scan centre; ~ is relative to the Bot)": "x y z (省略可・探索の中心。~ は Bot からの相対位置)",
    "health {health}/{max}": "体力 {health}/{max}",
    "food {food}": "満腹度 {food}",
    "Invalid entity type": "エンティティの種類が正しくありません",
    "No matching entity within reach": "届く範囲に該当するエンティティがいません",
    "No entity within reach": "届く範囲にエンティティがいません",
    "No entity with that ID is in view": "その ID のエンティティが見当たりません",
    "That entity is out of reach": "そのエンティティには届きません",
    "Bot is not riding": "Bot は何にも乗っていません",
    "The vehicle is not in view": "乗り物が見当たりません",
    "An entity interaction is already pending": "エンティティへの操作がすでに待機中です",
    "BDS decides reach, legality and inventory changes.": "届く距離、可否、インベントリの変化は BDS が決めます。",
    "break reachable blocks with the held tool (hold left-click)": (
        "持っている道具で届くブロックを壊す (左クリック長押し)"
    ),
    "once (default) breaks one block in sight; x y z breaks that block. ~ is relative to the Bot.": (
        "once (既定) は視線上のブロックを 1 つ壊し、x y z はそのブロックを壊します。~ は Bot からの相対です。"
    ),
    "continuous holds left-click along the Bot's sight, also after you log off; waits when empty.": (
        "continuous は視線の先で左クリックを押し続けます。ログアウト後も続き、ブロックがなければ待ちます。"
    ),
    "Other commands do not cancel it; only destroy stop, stop, death or disconnect end it.": (
        "ほかのコマンドでは止まりません。destroy stop、stop、死亡、切断でだけ終わります。"
    ),
    "for ends continuous mining after that many ticks, aborting a block in progress.": (
        "for を付けるとその tick 数で連続採掘を終え、壊している途中のブロックはやめます。"
    ),
    "count ends it after that many broken blocks; waiting costs nothing, and both limits combine.": (
        "count を付けるとその数のブロックを壊したところで終わり、待ち時間は消費しません。for と併用できます。"
    ),
    "No interval mode. No automatic walking; BDS controls speed, drops and durability.": (
        "interval はありません。自動では歩きません。速さ、ドロップ、耐久値は BDS が決めます。"
    ),
    "drop the selected item": "選択中のアイテムを捨てる",
    "drop drops one item; drop stack drops the selected stack.": "drop は 1 個、drop stack はスタックごと捨てます。",
    "halt movement and actions": "移動とアクションを止める",
    "Clears movement, actions, sprint and sneak; stays connected.": (
        "移動、アクション、スプリント、スニークを止めます。接続は切りません。"
    ),
    "check the command path": "コマンドが届くか確かめる",
    "Answers pong without touching the runtime.": "runtime を使わずに pong と答えます。",
    "list every Bot profile": "すべての Bot を一覧表示する",
    "Shows each profile name with its lifecycle state.": "Bot の名前と接続状態を表示します。",
    "open the Bot control forms (players only)": "Bot 操作フォームを開く (プレイヤーのみ)",
    "/bot or /bot menu lists every Bot; /bot <name> (or <name> menu) opens that Bot's actions directly.": (
        "/bot か /bot menu で Bot 一覧を、/bot <name> (または <name> menu) でその Bot の操作を開きます。"
    ),
    "Forms run the same /bot commands, so replies and permissions match typed commands.": (
        "フォームは同じ /bot コマンドを実行するので、返信も権限も入力したときと同じです。"
    ),
    "interact, rename, forget and spawn at coordinates stay command-only.": (
        "interact、rename、forget、座標を指定した spawn はコマンドでだけ使えます。"
    ),
    "show this help": "このヘルプを表示する",
    "Pages summarize commands; a command name shows detail.": (
        "ページ番号でコマンドの一覧、コマンド名で詳細を表示します。"
    ),
    # Command syntax errors.
    "{label} must be a number": "{label} は数値で指定してください",
    "{label} must be finite": "{label} は有限の数値で指定してください",
    "coordinate": "座標",
    "Action interval": "interval",
    "Hold": "hold",
    "Duration": "for",
    "Block count": "count",
    "relative coordinate": "相対座標",
    "Expected x y z coordinates": "x y z の座標が必要です",
    "Spawn syntax: at <x> <y> <z> [facing <yaw> <pitch>] [in <dimension>]": (
        "spawn の書き方: at <x> <y> <z> [facing <yaw> <pitch>] [in <dimension>]"
    ),
    "{label} must be an integer number of ticks": "{label} の tick 数は整数で指定してください",
    "{label} must be between 1 and 72000 ticks": "{label} の tick 数は 1 から 72000 で指定してください",
    "{label} must be an integer number of blocks": "{label} のブロック数は整数で指定してください",
    "{label} must be between 1 and 72000 blocks": "{label} のブロック数は 1 から 72000 で指定してください",
    "{action} accepts [once|continuous|interval <ticks>|stop]{hold} [for <ticks>]": (
        "{action} に使えるのは [once|continuous|interval <ticks>|stop]{hold} [for <ticks>] です"
    ),
    "{action} stop takes no ticks": "{action} stop には tick 数を付けられません",
    "{action} interval replaces once/continuous": "{action} の interval は once や continuous と一緒に使えません",
    "{action} once runs one time; use continuous or interval with for <ticks>": (
        "{action} once は 1 回だけです。for <ticks> は continuous か interval と使ってください"
    ),
    "Use interval must be longer than hold": "use の interval は hold より長くしてください",
    "Teleport requires a player or destination": "tp にはプレイヤーか行き先が必要です",
    "Teleport dimension syntax: in <dimension> <x> <y> <z>": (
        "tp でディメンションを指定する書き方: in <dimension> <x> <y> <z>"
    ),
    "facing requires a player or x y z": "facing にはプレイヤーか x y z が必要です",
    "Invalid teleport suffix": "tp の後ろの指定が正しくありません",
    "Help page must be from 1 to {total}": "ヘルプのページは 1 から {total} で指定してください",
    "Unknown help topic '{topic}'. Use /bot help <page> or /bot help <command>": (
        "ヘルプに '{topic}' はありません。/bot help <page> か /bot help <command> を使ってください"
    ),
    "Use /bot help <page> or /bot help <command>": "/bot help <page> か /bot help <command> を使ってください",
    "Expected /bot <name> <action>": "/bot <name> <action> の形で入力してください",
    "Spawn accepts no arguments or: at <x> <y> <z> ...": "spawn は引数なしか at <x> <y> <z> ... で使います",
    "move accepts forward|backward|left|right [for <ticks>], or stop": (
        "move に使えるのは forward|backward|left|right [for <ticks>] か stop です"
    ),
    "Use goto <player> or goto <x> <y> <z>": "goto <player> か goto <x> <y> <z> の形で指定してください",
    "Hotbar slot must be an integer from 1 to 9": "ホットバーのスロットは 1 から 9 の整数で指定してください",
    "Hotbar slot must be from 1 to 9": "ホットバーのスロットは 1 から 9 で指定してください",
    "radius accepts an integer from 2 to 32, or default": "radius に使えるのは 2 から 32 の整数か default です",
    "Chunk radius must be from 2 to 32": "チャンク半径は 2 から 32 で指定してください",
    "destroy for <ticks> and count <blocks> run continuous mining; one block has no duration": (
        "destroy for <ticks> と count <blocks> は連続採掘です。1 ブロックだけの採掘には指定できません"
    ),
    "destroy has no interval mode; destroy continuous waits for the next block automatically": (
        "destroy に interval はありません。destroy continuous は次のブロックを自動で待ちます"
    ),
    "Invalid block face": "ブロックの面の指定が正しくありません",
    "destroy accepts once, continuous, stop, [continuous] for <ticks> [count <blocks>], or x y z [face]": (
        "destroy に使えるのは once、continuous、stop、[continuous] for <ticks> [count <blocks>]、x y z [face] です"
    ),
    "Unknown or invalid Bot action: {operation}": "不明または正しくない Bot の操作です: {operation}",
    "{operation} failed: {error}": "{operation} に失敗しました: {error}",
    # Command replies.
    "menu is available only to players; use /bot help": "menu はプレイヤーだけが使えます。/bot help を使ってください",
    "runtime control is not configured": "runtime の制御が設定されていません",
    "no Bot profiles": "Bot はまだありません",
    "already connecting": "すでに接続中です",
    "already reconnecting": "すでに再接続中です",
    "already online": "すでにオンラインです",
    "already active": "すでに動いています",
    "Bot limit reached: {bots} online or connecting, max-bots is {limit}": (
        "Bot の上限に達しました: オンラインまたは接続中 {bots} 体、max-bots は {limit}"
    ),
    "No Bot can join: all {players} slots are kept for players (reserved-player-slots = {reserved})": (
        "Bot を参加させられません: {players} 枠すべてをプレイヤー用に確保しています "
        "(reserved-player-slots = {reserved})"
    ),
    "No free slot for another Bot: {used} of {players} slots in use, {reserved} kept for players": (
        "Bot の空き枠がありません: 全 {players} 枠のうち {used} 使用中、{reserved} 枠はプレイヤー用です"
    ),
    "You own {count} Bots, the most a controller may own on this server ({limit}); forget one first": (
        "Bot を {count} 体持っています。このサーバーで操作者が持てるのは {limit} 体までです。"
        "先に forget で 1 体を登録から外してください"
    ),
    "created and connecting": "作成して接続中",
    "{verb} ({where})": "{verb} ({where})",
    "at the world spawn": "ワールドのスポーン地点",
    "where it last was": "前回の場所",
    "teleported to {location}": "{location} にテレポートしました",
    "walking; see status for the result": "歩いています。結果は status で確認できます",
    " for {ticks} ticks": " ({ticks} tick の間)",
    " until {blocks} blocks": " ({blocks} ブロックまで)",
    "destroy continuous started{duration}{count}; destroy stop to cancel": (
        "destroy continuous を始めました{duration}{count}。destroy stop で止められます"
    ),
    "destroy stopped": "destroy を止めました",
    "destroying {block} at {position}; see status for the result": (
        "{position} の {block} を壊しています。結果は status で確認できます"
    ),
    "hotbar slot {slot}": "ホットバーのスロット {slot}",
    "hotbar slot {slot} selected": "ホットバーのスロット {slot} を選びました",
    "drop one item requested": "1 個捨てるよう要求しました",
    "drop stack requested": "スタックごと捨てるよう要求しました",
    "movement stopped": "移動を止めました",
    "movement set to {direction}{duration}": "移動を {direction} にしました{duration}",
    "look set to yaw={yaw} pitch={pitch}": "向きを yaw={yaw} pitch={pitch} にしました",
    ": hold {ticks} ticks, then release": " (毎回 {ticks} tick 押してから離す)",
    "{action} stopped": "{action} を止めました",
    "{action} started every {interval} ticks{hold}{duration}": (
        "{action} を {interval} tick ごとに始めました{hold}{duration}"
    ),
    "{action} repeating{hold}{duration}": "{action} を繰り返しています{hold}{duration}",
    "{action} started for {ticks} ticks, then releases": "{action} を {ticks} tick 押し続けてから離します",
    "{action} continuous started{duration}": "{action} continuous を始めました{duration}",
    "{action} once requested{hold}": "{action} once を要求しました{hold}",
    "{flag} on": "{flag} を on にしました",
    "{flag} off": "{flag} を off にしました",
    "movement and actions stopped (sprint/sneak off)": "移動とアクションを止めました (sprint と sneak も off)",
    "block interaction requested at {position} face={face}": "{position} の面 {face} への操作を要求しました",
    "renamed to {name} ({state})": "名前を {name} に変えました ({state})",
    "profile registration removed": "Bot の登録を削除しました",
    "{operation} requested ({state})": "{operation} を要求しました ({state})",
    # Status.
    "desired={state}": "目標={state}",
    "error={error}": "エラー={error}",
    "Bot override": "この Bot の設定",
    "shared default": "共通の既定値",
    "server confirmed {radius}": "サーバ確認済み {radius}",
    "server confirmation pending": "サーバの確認待ち",
    "applies when online": "オンライン時に反映",
    "chunk radius {radius} ({source}); {server}": "チャンク半径 {radius} ({source})、{server}",
    "move {direction} {ticks} ticks left": "move {direction} 残り {ticks} tick",
    "goto {phase}": "goto {phase}",
    "goto {phase} (waypoint {waypoint} of {waypoints})": "goto {phase} (経由地 {waypoint}/{waypoints})",
    "last goto: {reason}": "前回の goto: {reason}",
    "{ticks} ticks left": "残り {ticks} tick",
    "{count} left": "残り {count} 回",
    "{done} blocks": "{done} ブロック",
    "{done}/{total} blocks": "{done}/{total} ブロック",
    "inputs: {inputs}": "入力: {inputs}",
    "{block} at {position}": "{position} の {block}",
    "destroying {target}{mode}": "{target} を採掘中{mode}",
    "destroy continuous waiting for a block in sight{notes}": (
        "destroy continuous は視線の先のブロックを待っています{notes}"
    ),
    "last: {target}": "前回: {target}",
    "last destroy: {outcome}{target}": "前回の destroy: {outcome}{target}",
    "completed": "完了",
    "failed: {reason}": "失敗: {reason}",
    "canceled": "中止",
    "canceled: {reason}": "中止: {reason}",
    # Mining end reasons and notices.
    "block broken or changed": "ブロックが壊れたか変わりました",
    "stopped": "停止",
    "replaced": "置き換えられました",
    "replaced by a new target": "新しい対象に切り替え",
    "replaced by destroy continuous": "destroy continuous に切り替え",
    "canceled by teleport": "テレポートで中止",
    "canceled by dimension change": "ディメンションの移動で中止",
    "canceled by death": "死亡で中止",
    "Bot disconnected": "Bot が切断されました",
    "target out of reach": "対象に届きません",
    "lost contact with the Endbot plugin": "Endbot プラグインとの連絡が途絶えました",
    "block did not break within 10 minutes; protected or unbreakable?": (
        "10 分たってもブロックが壊れませんでした。保護されているか、壊せないブロックかもしれません"
    ),
    "duration elapsed": "指定の時間が終わりました",
    "block count reached": "指定のブロック数に達しました",
    "arrived": "到着しました",
    "the destination is too far to walk (at most 64 blocks horizontally and 24 vertically)": (
        "行き先は歩いて行ける範囲を超えています (水平64ブロック、垂直24ブロックまで)"
    ),
    "no safe walking path was found": "安全に歩ける道が見つかりませんでした",
    "the walking path search grew too large": "歩行経路の探索が大きくなりすぎました",
    "the terrain could not be read in time": "地形を時間内に読み取れませんでした",
    "the player kept moving away": "プレイヤーが動き続けて追いつけませんでした",
    "the player left or changed dimension": "プレイヤーが退出したか、ディメンションを移りました",
    "the Bot could not make progress": "Bot は進めなくなりました",
    "the walk timed out": "歩行が時間切れになりました",
    "canceled by mining": "採掘で中止",
    "canceled because a container opened": "コンテナが開かれたため中止",
    "canceled because the Bot disconnected": "Bot が切断されたため中止",
    "ended": "終了",
    "{command} stopped: {reason}": "{command} が止まりました: {reason}",
    "destroy is waiting: no {block} it can break within 6 blocks; move the Bot closer":
        "destroy は待機中です: 6ブロック以内に壊せる {block} がありません。Bot を近づけてください",
    "destroy continuous is waiting: no block it can break within 6 blocks":
        "destroy continuous は待機中です: 6ブロック以内に壊せるブロックがありません",
    "{command} is waiting: nothing to act on in reach":
        "{command} は待機中です: 届く範囲に対象がありません",
    "control permission revoked": "操作権限が取り消されました",
    "the Bot became private": "Bot が非公開になりました",
    "Bot was renamed or removed": "Bot の名前が変わったか、削除されました",
    # Dispatch and plugin.
    "Bot control permission was revoked; command canceled": "Bot の操作権限が取り消されたため、コマンドを中止しました",
    "internal command failure": "コマンドの内部エラーです",
    "you do not have Bot control permission": "Bot の操作権限がありません",
    "command service is unavailable": "コマンドを受け付けられません",
    "Endbot service is restarting": "Endbot サービスを再起動しています",
    "Endbot service restarted": "Endbot サービスが再起動しました",
    "Endbot plugin is disabled": "Endbot プラグインが無効になっています",
    "Command player is no longer online": "コマンドを出したプレイヤーがもういません",
    # World errors.
    "Bot is not present in the world": "Bot がワールドにいません",
    "look was not observed within {ticks} ticks": "{ticks} tick 以内に向きの反映を確認できませんでした",
    "tp me requires a player command source": "tp me はプレイヤーだけが使えます",
    "goto me requires a player command source": "goto me はプレイヤーだけが使えます",
    "coordinates must be three coordinates": "座標は 3 つ必要です",
    "feet must be three coordinates": "足元の座標は 3 つ必要です",
    "feet must be numeric coordinates": "足元の座標は数値で指定してください",
    "feet must be finite coordinates": "足元の座標は有限な数値である必要があります",
    "goto needs exactly one target or coordinates": "goto には target か coordinates のどちらか 1 つだけが必要です",
    "terrain reads are unavailable": "地形読み取りを利用できません",
    "visible-block scans are unavailable": "可視ブロック走査を利用できません",
    "budget must be a positive integer": "読み取り割り当て数は正の整数である必要があります",
    "goto requires the matching updated Endbot runtime": "goto には対応する新しい Endbot runtime が必要です",
    "goto is unavailable because endbotd navigation orchestration is not running": (
        "endbotd の歩行経路制御が動いていないため goto を利用できません"
    ),
    "navigation preparation was not acknowledged": "歩行開始の準備を runtime が確認しませんでした",
    "Bot is riding a vehicle; navigation requires walking": "Bot は乗車中です。歩行には降りる必要があります",
    "Bot is sneaking; navigation requires walking": "Bot はスニーク中です。歩行にはスニークを止める必要があります",
    "Player {name} is not online": "プレイヤー {name} はオンラインではありません",
    "Player {name} is in another dimension": "プレイヤー {name} は別のディメンションにいます",
    "Endstone rejected the teleport": "Endstone がテレポートを拒否しました",
    "An online player named {name} already exists": "{name} という名前のプレイヤーがすでにオンラインです",
    "Target block is out of reach (maximum {reach} blocks)": "対象のブロックに届きません (最大 {reach} ブロック)",
    "Target block overlaps the Bot's eye position": "対象のブロックが Bot の目の位置と重なっています",
    "Target is air or liquid": "対象が空気か液体です",
    "Target is blocked by another block": "対象がほかのブロックにさえぎられています",
    "Target is blocked by {block} at {x} {y} {z}": "対象が {x} {y} {z} の {block} にさえぎられています",
    "No block in the Bot's line of sight within {reach} blocks":
        "Bot の視線の先 {reach} ブロック以内にブロックがありません",
    "{block} cannot be destroyed in Survival": "サバイバルでは {block} を壊せません",
    "A dimension is required for this command source": "このコマンドの出し方ではディメンションの指定が必要です",
    "Relative coordinates require a player command source": "相対座標はプレイヤーだけが使えます",
    "Unknown dimension: {dimension}": "不明なディメンションです: {dimension}",
    # Forms.
    "JOIN": "接続",
    "RETRY": "再試行",
    "FAIL": "失敗",
    "Back to Bot list": "Bot 一覧に戻る",
    "Endbot: offline Bots": "Endbot: オフラインの Bot",
    "Pick a Bot.": "Bot を選んでください。",
    "Offline ({count})...": "オフライン ({count})...",
    "+ New Bot here": "+ ここに新しい Bot",
    "Manage groups...": "グループを管理...",
    "Pick a Bot. (/bot help lists commands)": "Bot を選んでください。(/bot help でコマンド一覧)",
    "No Bot profiles yet. Spawn one to start.": "Bot はまだいません。spawn して始めましょう。",
    "chunk radius {radius}{source}": "チャンク半径 {radius}{source}",
    " (shared)": " (共通)",
    "Back to Bot": "Bot に戻る",
    "{name}: {title}": "{name}: {title}",
    "movement": "移動",
    "teleport": "テレポート",
    "gameplay": "ゲームプレイ",
    "inventory": "インベントリ",
    "bot": "Bot",
    "Teleport to me": "自分のところへテレポート",
    "Teleport...": "テレポート...",
    "Stop everything": "すべて止める (stop)",
    "Movement...": "移動...",
    "Move...": "歩く (move)...",
    "Go to...": "行き先へ歩く (goto)...",
    "Jump...": "ジャンプ (jump)...",
    "Sprint / sneak...": "スプリント / スニーク...",
    "Look...": "向きを変える (look)...",
    "Gameplay...": "ゲームプレイ...",
    "Attack...": "攻撃 (attack)...",
    "Use item...": "アイテムを使う (use)...",
    "Destroy blocks...": "ブロックを壊す (destroy)...",
    "Inventory...": "インベントリ...",
    "Hotbar slot...": "ホットバーのスロット (hotbar)...",
    "Drop item...": "アイテムを捨てる (drop)...",
    "Bot...": "Bot...",
    "Reconnect": "再接続 (reconnect)",
    "Despawn...": "オフラインにする (despawn)...",
    "Chunk radius...": "チャンク半径 (radius)...",
    "Resume (where it was)": "前回の場所で再開 (resume)",
    "Spawn here": "ここに出す (spawn)",
    "mining continuous": "連続採掘中",
    "mining active": "採掘中",
    "Spawn a new Bot": "新しい Bot を出す",
    "Bot name (letters, digits, underscore; up to 16)": "Bot の名前 (英数字とアンダースコア、16 文字まで)",
    "Spawn": "出す",
    "enter a Bot name": "Bot の名前を入力してください",
    "Or look at x y z (overrides the sliders; ~ is relative to the Bot)": (
        "または look at x y z (スライダーより優先。~ は Bot からの相対)"
    ),
    "Look": "向く",
    "Sprint": "スプリント",
    "Sneak": "スニーク",
    "no change": "変更しない",
    "Apply": "適用",
    "Run": "実行",
    "20 = 1 second": "20 で 1 秒",
    "for <ticks> (optional; {ticks}; blank = until stopped)": "for <ticks> (任意。{ticks}。空欄なら止めるまで)",
    "count <blocks> (optional; stop after that many blocks)": (
        "count <blocks> (任意。その数のブロックを壊したら停止)"
    ),
    "hold <ticks> (optional; charge each press, then release)": "hold <ticks> (任意。押すたびにこの長さためてから離す)",
    "interval <ticks> ({ticks})": "interval <ticks> ({ticks})",
    "count <n> (optional; stop after that many times)": "count <n> (任意。その回数に達したら停止)",
    "count <n> (optional; stop after that many hits on an entity; a swing at nothing is not counted)": (
        "count <n> (任意。エンティティに当たった回数で停止。空振りは数えない)"
    ),
    "count <n> (optional; hits on an entity, per Bot; a swing at nothing is not counted)": (
        "count <n> (任意。各 Bot がエンティティに当たった回数。空振りは数えない)"
    ),
    "count <n> (optional; stop after that many presses)": "count <n> (任意。その回数だけ押したら停止)",
    "count <n> (optional; needs hold; stop after that many presses)": (
        "count <n> (任意。hold が必要。その回数だけ押したら停止)"
    ),
    "interval <ticks> (only with mode interval; {ticks})": "interval <ticks> (mode が interval のときだけ。{ticks})",
    "within <area> (optional; r, r of x y z, x y z or x1 y1 z1 x2 y2 z2; see /bot help area)": (
        "within <area> (任意。r、r of x y z、x y z、x1 y1 z1 x2 y2 z2 のどれか。/bot help area を参照)"
    ),
    "except <area> (optional; same forms; leaves those blocks out)": (
        "except <area> (任意。書き方は同じ。その範囲のブロックを除く)"
    ),
    "within <area> (only with mode continuous; r, r of x y z, x y z or x1 y1 z1 x2 y2 z2)": (
        "within <area> (mode が continuous のときだけ。r、r of x y z、x y z、x1 y1 z1 x2 y2 z2 のどれか)"
    ),
    "except <area> (only with mode continuous; same forms; leaves those blocks out)": (
        "except <area> (mode が continuous のときだけ。書き方は同じ。その範囲のブロックを除く)"
    ),
    "for <ticks> ({ticks})": "for <ticks> ({ticks})",
    "Pick a mode, as in the typed command. Ticks: {ticks}.": "コマンドと同じ mode を選んでください。tick: {ticks}。",
    "Pick what to aim at. Its form then asks how it repeats. Ticks: {ticks}.": (
        "狙う先を選んでください。繰り返し方は次のフォームで決めます。tick: {ticks}。"
    ),
    "Crosshair...": "クロスヘア...",
    "enter {clause} <ticks>": "{clause} <ticks> を入力してください",
    "direction": "方向",
    "x y z (~ is relative to the Bot)": "x y z (~ は Bot からの相対)",
    "automatic": "自動",
    "Destination": "行き先",
    "Dimension (for coordinates)": "ディメンション (座標のとき)",
    "Not specified": "指定しない",
    "Overworld": "オーバーワールド",
    "Nether": "ネザー",
    "The End": "ジ・エンド",
    "coordinates below": "下の座標",
    "x y z (coordinates only; ~ is relative to you)": "x y z (座標のときだけ。~ は自分からの相対)",
    "Teleport": "テレポート",
    "Go": "歩く",
    "Hotbar slot": "ホットバーのスロット",
    "Select": "選ぶ",
    "one item": "1 個",
    "whole stack": "スタックごと",
    "Amount from the selected hotbar slot": "選択中のスロットから捨てる量",
    "Drop": "捨てる",
    "{name}: chunk radius": "{name}: チャンク半径",
    "Use the shared default": "共通の既定値を使う",
    "Chunk radius (this Bot only)": "チャンク半径 (この Bot だけ)",
    "Take {name} offline? It stays registered; resume or spawn brings it back.": (
        "{name} をオフラインにしますか? 登録は残り、resume か spawn で戻せます。"
    ),
    "Despawn": "オフラインにする",
    "Cancel": "キャンセル",
    "the form response was not understood": "フォームの応答を読み取れませんでした",
    "enter exactly three coordinates: x y z": "座標は x y z の 3 つを入力してください",
    "nothing to change": "変更はありません",
    "Unknown Endbot command root": "Endbotコマンドの種類が不明です",
}

JA.update({
    "Delete": "削除",
    "Scripts...": "スクリプト...",
    "+ New script...": "+ 新しいスクリプト...",
    "Endbot: scripts": "Endbot: スクリプト",
    "Pick a script.": "スクリプトを選んでください。",
    "Script templates": "スクリプトのテンプレート",
    "New script": "新しいスクリプト",
    "Group row": "グループを一列に並べる",
    "Simple patrol": "簡単な巡回",
    "Mine at spots": "指定地点で採掘",
    "Blank script": "空のスクリプト",
    "Delete script": "スクリプトを削除",
    "Delete script {name}?": "スクリプト {name} を削除しますか?",
    "Stop runs": "実行を停止",
    "Pick a template to start a new script, or read one from a held book.":
        "テンプレートを選んで新しいスクリプトを作るか、手に持った本から読み込みます。",
    "Name it and save; then change lines with Edit lines.": "名前を付けて保存し、行の編集で行を直します。",
    "Edit the whole script, name it, then save it. This field needs the optional Endbot UI resource pack; without "
    "it, turn on Save as shown and change lines after saving.":
        "スクリプト全体を編集し、名前を付けて保存します。この欄には任意導入の Endbot UI リソースパックが必要です。"
        "パックがない場合は表示どおりに保存をオンにし、保存後に行を直してください。",
    "Save as shown (without the UI pack)": "表示どおりに保存 (UI パックなし)",
    "The line breaks were lost, so nothing was saved. This needs the Endbot UI resource pack; turn on Save as "
    "shown, then edit lines one at a time.":
        "改行が失われたため、保存しませんでした。この欄には Endbot UI リソースパックが必要です。"
        "表示どおりに保存をオンにしてから、行を 1 行ずつ編集してください。",
    "... {count} more lines; see /botscript show {name}": "... ほか {count} 行。/botscript show {name} で表示できます",
    "Edit lines...": "行を編集...",
    "More...": "その他...",
    "Back": "戻る",
    "{name}: line {line}": "{name}: {line} 行目",
    "Line {line}": "{line} 行目",
    "Add a line below (optional)": "下に行を追加 (省略可)",
    "Delete this line": "この行を削除",
    "Add a first line": "先頭に行を追加",
    "Add a line at the end": "末尾に行を追加",
    "+ Add a first line": "+ 先頭に行を追加",
    "+ Add a line at the end": "+ 末尾に行を追加",
    "New line": "新しい行",
    "Replace all from held book": "手に持った本で全体を置き換え",
    "Edit all at once (UI pack)...": "全体をまとめて編集 (UIパック)...",
    "{name}: whole script": "{name}: 全体",
    "Script source": "スクリプトのソース",
    "Edit the whole script, with line breaks. This field needs the optional Endbot UI resource pack; without it, "
    "saving is refused.":
        "スクリプト全体を改行ごと編集します。この欄には任意導入の Endbot UI リソースパックが必要です。"
        "パックがないと保存は拒否されます。",
    "The line breaks were lost, so nothing was saved. This needs the Endbot UI resource pack; use the line "
    "buttons or a book instead.":
        "改行が失われたため、保存しませんでした。この欄には Endbot UI リソースパックが必要です。"
        "行ボタンか本を使ってください。",
    "Tap a line to change or delete it, or to add a line below it.":
        "行を押すと、その行の変更、削除、下への行の追加ができます。",
    "Run or edit this shared script.": "この共有スクリプトを実行または編集します。",
    "Script name": "スクリプト名",
    "Save": "保存",
    "{name} ({kind})": "{name} ({kind})",
    "Previous page": "前のページ",
    "Next page": "次のページ",
    "No targets available for script parameters": "スクリプトの引数に選べる対象がありません",
    "This script also uses: {names}": "このスクリプトは次の機能も使います: {names}",
    "Trigger name (empty: {name})": "トリガー名 (空欄なら {name})",
    "Shared: others can see this trigger": "共有: ほかの人にもこのトリガーを見せる",
    "Script {name} does not exist": "スクリプト {name} は存在しません",
    "Script source is empty or too large": "ソースが空か、サイズの上限を超えています",
    "Script changed; reopen the menu": "スクリプトが変更されました。メニューを開き直してください",
    "Script parameter target changed; reopen the menu": "引数の対象が変更されました。メニューを開き直してください",
    "Stored script limit reached": "保存できるスクリプト数の上限に達しました",
    "Invalid script parameter declarations": "スクリプトの引数宣言が正しくありません",
    "Script parameters must be an array": "引数宣言は配列で指定してください (名前付きキーは使えません)",
    "Invalid script parameter name": "引数名は英字か下線で始まる32文字以内の英数字と下線で指定してください",
    "Duplicate script parameter name": "引数名が重複しています",
    "Unknown script parameter type": "不明な引数の型です",
    "Invalid script parameter default": "引数の初期値が型に合っていません",
    "Script parameter declaration at {location}: {error}": "{location} の引数宣言: {error}",
    "requires expects a list of capability names": "requires には capability 名のリストを指定してください",
    "declare requires before params": "requires は params より前に宣言してください",
    "declare requires exactly once": "requires は 1 回だけ宣言してください",
    "Unknown capability in requires: {name}": "requires に不明な capability があります: {name}",
    "Script requires changed between inspection and run": "スクリプトの requires が確認時と実行時で異なります",
    "Too many script arguments": "スクリプトの引数が多すぎます",
    "Unknown script argument": "不明なスクリプト引数です",
    "Invalid script argument: {name} ({kind})": "スクリプト引数が正しくありません: {name} ({kind})",
    "Script argument {name} must be an absolute position here (x y z, no ~)":
        "スクリプト引数 {name} には、ここでは絶対座標 (x y z、~ なし) を指定してください",
    "scripting runner not built/installed": "スクリプト実行プログラムがビルドまたはインストールされていません",
    "Script protocol frame too large": "スクリプトの通信データが上限を超えています",
    "Script stopped or time limit reached": "スクリプトが停止されたか、制限時間に達しました",
    "Script runner failed: {error}": "スクリプト実行プログラムでエラー: {error}",
    "Script runner did not respond in time; the server may be busy, try again":
        "スクリプト実行プログラムが時間内に応答しませんでした。サーバーが混み合っている可能性があります。もう一度試してください",
    "Script runner OS confinement failed; see the server log": (
        "スクリプト実行プログラムの OS 制限を設定できません。サーバーログを確認してください"
    ),
    "Script runner process memory allocation failed": "スクリプト実行プログラムのプロセスメモリを確保できません",
    "Script runner exceeded the CPU time limit": "スクリプト実行プログラムが CPU 時間の上限を超えました",
    "Scripting is disabled; enable it in config.toml and restart": (
        "スクリプトは無効です。config.toml で有効にして再起動してください"
    ),
    "Scripts file must not be a symlink": "スクリプトの保存ファイルにシンボリックリンクは使えません",
    "Script service is closed": "スクリプトサービスは停止しています",
    "Scripts are unavailable; see the server log": "スクリプトを利用できません。サーバーログを確認してください",
    "Script authority was revoked": "スクリプトの操作権限が取り消されました",
    "Script declaration failed: {error}": "スクリプトの引数宣言に失敗: {error}",
    "Start the script with params {} (or params { param... }) before other code":
        "スクリプトの最初に params {} (引数があれば params { param... }) を書いてください",
    "Script concurrency limit reached": "同時実行できるスクリプト数の上限に達しました",
    "Script operation rate limit reached": "スクリプトの操作頻度が上限を超えました",
    "Invalid script group target": "スクリプトのグループ対象が正しくありません",
    "Invalid script runner request": "スクリプト実行プログラムからの要求が正しくありません",
    "Ownership could not be saved; see the server log":
        "持ち主の情報を保存できませんでした。サーバーのログを確認してください",
    "Groups could not be saved; see the server log": "グループを保存できませんでした。サーバーのログを確認してください",
    "Only the owner {owner} may change script {name}; use Copy and edit":
        "スクリプト {name} を変更できるのは持ち主の {owner} だけです。コピーして編集を使ってください",
    "Script {name} now belongs to {owner}": "スクリプト {name} の持ち主は {owner} になりました",
    "File scripts have no owner; the file is the source":
        "ファイルのスクリプトには持ち主がいません。ファイルが本体です",
    "Use /botscript owner <name> <GamerTag>": "/botscript owner <name> <GamerTag> を使ってください",
    "Script {name} already exists": "スクリプト {name} はすでにあります",
    "Script {name} is built into Endbot; use Copy and edit":
        "スクリプト {name} は Endbot に組み込まれています。コピーして編集してください",
    "Script {name} copied to {copy}": "スクリプト {name} を {copy} にコピーしました",
    "Script {name} is now {visibility}": "スクリプト {name} を{visibility}にしました",
    "no earlier revisions": "以前の版はありません",
    "Script {name} restored to revision {index}": "スクリプト {name} を版 {index} に戻しました",
    "private": "非公開",
    "shared": "共有",
    "Script revision is out of range": "スクリプトの版の番号が範囲外です",
    "Script visibility must be private or shared": "公開範囲は private か shared です",
    "yours": "自分",
    "unowned": "持ち主なし",
    "Make private": "非公開にする",
    "Share with controllers": "操作者に共有する",
    "Earlier revisions...": "以前の版...",
    "Copy and edit...": "コピーして編集...",
    "Your script ({visibility}).": "自分のスクリプトです (公開範囲: {visibility})。",
    "Shared by {owner}. Run it, or copy it to edit your own.":
        "{owner} が共有しています。実行するか、コピーして自分用に編集できます。",
    "Shared by {owner}. Run it.": "{owner} が共有しています。実行できます。",
    "From {file}. Run it; the operator edits the file.":
        "{file} から読み込んだスクリプトです。実行できます。ファイルはオペレーターが編集します。",
    "{index}: {saved}, {lines} lines": "{index}: {saved}、{lines} 行",
    "Restore revision": "版を戻す",
    "Restore {name} to revision {line}? The current source stays in the history.":
        "{name} を版 {line} に戻しますか? 今のソースは履歴に残ります。",
    "Restore": "戻す",
    "Earlier revisions, newest first.": "以前の版 (新しい順)。",
    "Drop slots are 1 to 36, offhand, head, chest, legs or feet":
        "落とすスロットは 1 から 36、offhand、head、chest、legs、feet です",
    "No {item} in the inventory": "持ち物に {item} はありません",
    "Coordinates must be within the world (at most 30000000 from 0)":
        "座標はワールドの範囲内 (0 から 30000000 以内) にしてください",
    "Bot inventory is not synchronized yet; try again": "Bot の持ち物がまだ同期されていません。もう一度試してください",
    "Use interact, interact <x> <y> <z> [face], interact <block type> or interact @<entity>, "
    "then [continuous|interval <ticks>] [for <ticks>] [count <n>] or stop":
        "interact、interact <x> <y> <z> [face]、interact <block type>、interact @<entity> のどれかに、"
        "必要なら [continuous|interval <ticks>] [for <ticks>] [count <n>] か stop を続けてください",
    "Invalid script wait": "スクリプトの待機時間が正しくありません",
    "Invalid script target": "スクリプトの対象が正しくありません",
    "Invalid Bot or Group name": "Bot またはグループの名前が正しくありません",
    "Your role can run scripts but not create or change them; ask the operator for the scripter role":
        "あなたのロールではスクリプトの実行はできますが、作成や変更はできません。"
        "オペレーターに scripter ロールを依頼してください",
    "Script input cleanup failed; use /bot stop": "スクリプトの入力停止に失敗しました。/bot stop を使ってください",
    "Script {name} ({run}) ended: {reason}": "スクリプト {name} ({run}) が終了: {reason}",
    "Script help: list | show <name> [page] | run <name> [args...] | runs | stop <id|name|all> | delete <name> "
    "| copy <name> <new> | visibility <name> shared|private | owner <name> <GamerTag> | history <name> "
    "| restore <name> <n> | rename <name> <new> | import <name> | export <name> [overwrite] | reload "
    "| trigger add|list|show|enable|disable|remove|set|visibility | menu":
        "スクリプト: list | show <name> [page] | run <name> [args...] | runs | stop <id|name|all> "
        "| delete <name> | copy <name> <new> | visibility <name> shared|private | owner <name> <GamerTag> "
        "| history <name> "
        "| restore <name> <n> | rename <name> <new> | import <name> | export <name> [overwrite] | reload "
        "| trigger add|list|show|enable|disable|remove|set|visibility | menu",
    "Loaded {count} script files from {folder}": "{folder} からスクリプトファイルを {count} 件読み込みました",
    "Script {name} comes from a file; edit the file, then /botscript reload":
        "スクリプト {name} はファイルから読み込んだものです。"
        "ファイルを編集してから /botscript reload してください",
    "The script folder must be a regular directory": "スクリプトのフォルダーは通常のディレクトリにしてください",
    "Script files must be regular files, not links": "スクリプトファイルはリンクではなく通常のファイルにしてください",
    "Script files must be UTF-8 text": "スクリプトファイルは UTF-8 のテキストにしてください",
    "Loaded without a declaration check: {error}": "引数宣言を確認せずに読み込みました: {error}",
    "Too many script files (at most {limit})": "スクリプトファイルが多すぎます (上限 {limit} 件)",
    "Script names must start with a letter/underscore and contain 1-16 letters, digits or underscores":
        "スクリプト名は英字か下線で始まる 1 から 16 文字の英数字と下線にしてください",
    "Script {name} already has the book's source": "スクリプト {name} はすでに本と同じ内容です",
    "log limit reached; further logs are dropped": "ログの上限に達しました。以降のログは記録されません",
    "operation rate limit reached; operations now wait for a free slot":
        "操作頻度の上限に達しました。以降の操作は空きを待って実行されます",
    "({count} log lines not shown)": "(ログ {count} 行を省略)",
    "Not loaded: Endbot has a built-in script named {name}":
        "読み込みませんでした。Endbot に同じ名前の組み込みスクリプト {name} があります",
    "Not loaded: a stored script named {name} already exists":
        "読み込みませんでした。同じ名前の保存済みスクリプト {name} があります",
    "Not loaded: a stored script named {name} already exists (owner {owner})":
        "読み込みませんでした。同じ名前の保存済みスクリプト {name} があります (持ち主 {owner})",
    "file": "ファイル",
    "From {file}. Run it, or copy it to edit in game; the operator edits the file.":
        "{file} から読み込んだスクリプトです。実行するか、コピーするとゲーム内で編集できます。"
        "元のファイルは運用者が編集します。",
    "Reload script files": "スクリプトファイルを再読み込み",
    "Arguments follow declaration order, then name=value for any parameter; "
    "quote positions. Create/edit in the menu, or import from a held book and quill.":
        "引数は宣言順で、その後に name=値 で任意の引数を指定できます。座標は引用符で囲みます。"
        "作成と編集はメニューか、手に持った本と羽根ペンからの取り込みで行います。",
    "Rename...": "名前を変更...",
    "Rename script": "スクリプトの名前を変更",
    "New name": "新しい名前",
    "Rename": "変更",
    "Script {name} renamed to {new}": "スクリプト {name} の名前を {new} に変更しました",
    "Script argument {name} is given twice": "スクリプトの引数 {name} が2回指定されています",
    "Positional script arguments must come before name=value arguments":
        "順番どおりの引数は name=値 の引数より前に書いてください",
    "Import from a book": "本から取り込む",
    "Import": "取り込む",
    "From held book...": "手に持った本から...",
    "Write into held book": "手に持った本に書き出す",
    "Hold the book in your main hand. Pages are joined with line breaks.":
        "本を利き手に持ってください。ページは改行でつながります。",
    "Script {name} imported from the book ({lines} lines)": "スクリプト {name} を本から取り込みました ({lines} 行)",
    "Script {name} written into the book ({pages} pages)": "スクリプト {name} を本に書き出しました ({pages} ページ)",
    "Book export is disabled on this server": "このサーバーでは本への書き出しは無効です",
    "Books are unavailable without the world adapter": "ワールドに接続できないため本を使えません",
    "The book is empty": "本が空です",
    "The script is empty": "スクリプトが空です",
    "Line {line} is longer than a book page ({limit} characters)":
        "{line} 行目が本の1ページ ({limit} 文字) より長いです",
    "The script does not fit in one book ({pages} of {limit} pages)":
        "スクリプトが本1冊に収まりません ({pages} ページ / 上限 {limit} ページ)",
    "Hold a book and quill or a written book in your main hand": "本と羽根ペンか署名済みの本を利き手に持ってください",
    "Hold a book and quill in your main hand": "本と羽根ペンを利き手に持ってください",
    "The book changed; check it again": "本の内容が変わりました。もう一度確認してください",
    "The book and quill is not empty; hold an empty one or add overwrite":
        "本と羽根ペンが空ではありません。空のものを持つか、overwrite を付けてください",
    "Replace from book": "本で置き換え",
    "Replace all of {name} ({old} lines) with the book below ({new} lines)? "
    "The current source stays in Earlier revisions.":
        "{name} ({old} 行) の全体を下の本の内容 ({new} 行) で置き換えますか? 今のソースは以前の版に残ります。",
    "Replace": "置き換える",
    "Overwrite the book": "本を上書き",
    "This book and quill already has writing ({pages} pages). Overwrite it with {name}? "
    "Its current text is lost.":
        "この本と羽根ペンにはすでに書き込みがあります ({pages} ページ)。"
        "{name} で上書きしますか? 今の内容は失われます。",
    "Overwrite": "上書きする",
    "... {count} more lines": "... ほか {count} 行",
    "The book and quill is not empty; hold an empty one": "本と羽根ペンが空ではありません。空のものを持ってください",
    "No stored scripts": "保存されたスクリプトはありません",
    "No active script runs": "実行中のスクリプトはありません",
    "Stopping {count} script runs": "スクリプト {count} 件を停止します",
    "Script {name} saved": "スクリプト {name} を保存しました",
    "Use /botscript help": "/botscript help を使ってください",
    "share and private were replaced by visibility <name> shared|private":
        "share と private は visibility <name> shared|private に変わりました",
    "Script source page is out of range": "ソースのページ番号が範囲外です",
    "Script {name} deleted": "スクリプト {name} を削除しました",
    "Script {name} started: {run}": "スクリプト {name} を開始: {run}",
    "Script menu is available only to players": "スクリプトメニューはプレイヤーのみ利用できます",
    "Use /botweb link, /botweb unlink or /botweb status":
        "/botweb link、/botweb unlink、/botweb status のいずれかを使ってください",
    "The web is not available on this server": "このサーバーでは Web を利用できません",
    "Web help: link (a code for the web page) | status | unlink (delete your web account) | help":
        "Web のヘルプ: link (Web ページ用のコード) | status | unlink (Web アカウントを削除) | help",
    "A passkey was added to your web account": "Web アカウントにパスキーが追加されました",
    "This player has no web account": "このプレイヤーの Web アカウントはありません",
    "This player has no web account; /botweb link creates one":
        "このプレイヤーの Web アカウントはありません。/botweb link で作成できます",
    "The web account could not be removed; try again": "Web アカウントを削除できませんでした。もう一度試してください",
    "Web account removed; its passkeys and sessions no longer work":
        "Web アカウントを削除しました。パスキーとセッションは使えなくなりました",
    "Web link code: {code} (5 minutes, one use). Enter it at {origin}":
        "Web リンクコード: {code} (有効 5 分、1 回のみ)。{origin} で入力してください",
    "Web account linked: {passkeys} passkeys, {sessions} sessions":
        "Web アカウントはリンク済みです: パスキー {passkeys} 件、セッション {sessions} 件",
})

# Events and watches (BOT-022).
JA.update({
    "Watch filter {field} must be an area (area.cell, area.box or area.sphere)":
        "watch のフィルタ {field} には範囲 (area.cell、area.box、area.sphere) を指定してください",
    "Watch filter {field}: {reason}": "watch のフィルタ {field}: {reason}",
    "Watch filter {field} must be a block name": "watch のフィルタ {field} にはブロック名を指定してください",
    "Watch filter {field} must be one of {choices}": "watch のフィルタ {field} は {choices} のいずれかです",
    "Watch filter {field} must be a name": "watch のフィルタ {field} には名前を指定してください",
    "Watch filter {field} must be a whole number": "watch のフィルタ {field} には整数を指定してください",
    "Watch filter {field} must be text": "watch のフィルタ {field} には文字列を指定してください",
    "Watch filter {field} must be a duration from 10s to 24h (such as 30s, 5m or 2h)":
        "watch のフィルタ {field} には 10s から 24h の長さ (例: 30s、5m、2h) を指定してください",
    "Watch filter {field} must be a time of day as HH:MM, from 00:00 to 23:59":
        "watch のフィルタ {field} には HH:MM の時刻 (00:00 から 23:59) を指定してください",
    "Watch filter {field} has an unknown type": "watch のフィルタ {field} の型が不明です",
    "Watch filter {field} is too long": "watch のフィルタ {field} が長すぎます",
    "Watch filter {field} may remove at most {limit} areas":
        "watch のフィルタ {field} で除外できる範囲は最大 {limit} 個です",
    "Unknown event kind {kind}; known kinds: {known}": "イベント種別 {kind} はありません。使える種別: {known}",
    "world.players() needs {capability} in requires {{}}":
        "world.players() を使うには requires {{}} に {capability} が必要です",
    "Watching {kind} needs {capability} in requires {{}}":
        "{kind} を watch するには requires {{}} に {capability} が必要です",
    "A watch filter must be a table": "watch のフィルタはテーブルで指定してください",
    "{kind} has no filter {field}; filters: {known}": "{kind} にフィルタ {field} はありません。フィルタ: {known}",
    "{kind} needs a filter: {choices}": "{kind} にはフィルタが必要です: {choices}",
    "A watched area needs absolute coordinates; build it from a position":
        "watch する範囲には絶対座標が必要です。位置から範囲を作ってください",
    "A watched area needs a shape": "watch する範囲には形が必要です",
    "A watched area may hold at most {limit} blocks; this one holds {count}":
        "watch できる範囲は最大 {limit} ブロックです。この範囲は {count} ブロックあります",
    "Unknown event kind {kind}": "イベント種別 {kind} はありません",
    "{kind} is turned off on this server; the operator turns it on in [events]":
        "{kind} はこのサーバーでは無効です。運用者が [events] で有効にできます",
    "The server watches at most {limit} blocks; this watch would make it {count}":
        "サーバーが watch できるのは最大 {limit} ブロックです。この watch で {count} ブロックになります",
    "Watches need endbotd; they are not available here": "watch には endbotd が必要です。ここでは使えません",
    "A run may hold at most {limit} watches": "1 回の実行で持てる watch は最大 {limit} 個です",
    "A controller may watch at most {limit} blocks ([limits] max-watched-blocks-per-controller); this watch would "
    "make it {count}":
        "コントローラーが watch できるのは最大 {limit} ブロックです ([limits] max-watched-blocks-per-controller)。"
        "この watch で {count} ブロックになります",
    "A controller may hold at most {limit} watches ([limits] max-watches-per-controller)":
        "コントローラーが持てる watch は最大 {limit} 個です ([limits] max-watches-per-controller)",
    "Unknown or closed watch": "その watch はないか、閉じられています",
    "Trigger {name} paused: {reason}; /botscript trigger enable {name} approves it again":
        "トリガー {name} が一時停止しました: {reason}。/botscript trigger enable {name} で承認し直せます",
    "Trigger {name} was disabled: {reason}": "トリガー {name} は無効になりました: {reason}",
    "Trigger {name} could not start: {reason}; occurrences are skipped until it can":
        "トリガー {name} を開始できませんでした: {reason}。開始できるようになるまで occurrence はスキップされます",
    "Trigger {name} reached {limit} starts per minute; occurrences wait until the minute allows more":
        "トリガー {name} は 1 分あたりの開始回数の上限 {limit} に達しました。"
        "上限に空きができるまで occurrence は待機します",
    "Trigger {name} reached {limit} starts per minute; occurrences are skipped until the minute allows more":
        "トリガー {name} は 1 分あたりの開始回数の上限 {limit} に達しました。"
        "上限に空きができるまで occurrence はスキップされます",
    "Triggers are unavailable": "トリガーは利用できません",
    "Triggers are turned off on this server": "このサーバーではトリガーが無効です",
    "A controller may have at most {limit} armed triggers": "コントローラーが持てる有効なトリガーは最大 {limit} 個です",
    "Trigger {name} does not exist": "トリガー {name} はありません",
    "Only the owner {owner} may change trigger {name}":
        "トリガー {name} を変更できるのは持ち主の {owner} だけです",
    "Script {name} has no param.event, so a trigger cannot start it":
        "スクリプト {name} には param.event がないため、トリガーから開始できません",
    "rate limit": "開始回数の上限",
    "The owner {owner} of trigger {name} no longer holds a controller grant":
        "トリガー {name} の所有者 {owner} はもうコントローラー権限を持っていません",
    "owner revoked": "所有者の権限が取り消されました",
})

# Triggers: commands and forms (BOT-022 step 5c).
JA.update({
    "Triggers need endbotd; they are not available here": "トリガーには endbotd が必要です。ここでは使えません",
    "Use /botscript trigger add|list|show|enable|disable|remove|set|visibility ...":
        "/botscript trigger add|list|show|enable|disable|remove|set|visibility ... を使ってください",
    "Use /botscript trigger show <name>": "/botscript trigger show <name> を使ってください",
    "Use /botscript trigger set <name> <policy>=<value> ...":
        "/botscript trigger set <name> <policy>=<value> ... を使ってください",
    "Use /botscript trigger add <script> <kind> [field=value ...] [-- <args>]":
        "/botscript trigger add <script> <kind> [field=value ...] [-- <args>] を使ってください",
    "Trigger {name} armed for {kind}": "トリガー {name} を {kind} で有効にしました",
    "Trigger {name} armed; it runs {script} with: {declaration}":
        "トリガー {name} を有効にしました。{script} を次で実行します: {declaration}",
    "basic only": "基本機能のみ",
    "Trigger {name} disabled": "トリガー {name} を無効にしました",
    "Trigger {name} removed": "トリガー {name} を削除しました",
    "Trigger {name}: {policy}": "トリガー {name}: {policy}",
    "Trigger {name} is now {visibility}": "トリガー {name} は {visibility} になりました",
    "Trigger visibility must be shared or private": "トリガーの公開範囲は shared か private で指定してください",
    "Trigger filter {field}: {reason}": "トリガーのフィルタ {field}: {reason}",
    "Trigger filter {field} must be a whole number": "トリガーのフィルタ {field} には整数を指定してください",
    "Trigger policy concurrency must be skip, queue or parallel":
        "トリガーの concurrency は skip、queue、parallel のいずれかです",
    "Trigger policy {field} must be an integer": "トリガーの {field} には整数を指定してください",
    "Unknown trigger policy {field}; policies: concurrency, cooldown, startsPerMinute, queue":
        "不明なトリガーポリシー {field} です。指定できる項目: concurrency、cooldown、startsPerMinute、queue",
    "Trigger {name} does not exist": "トリガー {name} は存在しません",
    "Only the owner {owner} may change trigger {name}":
        "トリガー {name} を変更できるのは所有者 {owner} だけです",
    "A controller may have at most {limit} armed triggers":
        "1 人のコントローラーが持てる有効なトリガーは最大 {limit} 個です",
    "No Bot is named {bot}: trigger {name} is armed, but its bot filter matches nothing until a Bot has that name":
        "{bot} という名前の Bot はありません。トリガー {name} は有効になりましたが、"
        "その名前の Bot ができるまで、bot フィルターは何にも一致しません",
    "A controller may store at most {limit} triggers, armed or not; remove one to add another":
        "1 人のコントローラーが保存できるトリガーは、有効でないものも含めて最大 {limit} 個です。"
        "追加するには、どれかを削除してください",
    "Triggers are turned off on this server": "このサーバーではトリガーは無効です",
    "Script {name} has no param.event, so a trigger cannot start it":
        "スクリプト {name} には param.event がないため、トリガーで開始できません",
    "armed": "作動中",
    "paused": "一時停止",
    "disabled": "無効",
    "declaration grew": "宣言が広がりました",
    "arguments no longer valid": "引数が無効になりました",
    "script changed": "他の人のスクリプトが変更されました",
    "script unavailable": "スクリプトを利用できません",
    "kind unavailable": "イベント種別を利用できません",
    "disabled by its owner": "所有者が無効にしました",
    "No triggers": "トリガーはありません",
    "{name}: {kind} -> {script} ({status})": "{name}: {kind} -> {script} ({status})",
    "{name} ({owner}) {kind} -> {script}: {status}": "{name} ({owner}) {kind} -> {script}: {status}",
    "{name} ({owner}) {kind} -> {script}: {status} ({reason})":
        "{name} ({owner}) {kind} -> {script}: {status} ({reason})",
    "concurrency {concurrency}, cooldown {cooldown}, startsPerMinute {startsPerMinute}, queue {queue}":
        "concurrency {concurrency}、cooldown {cooldown}、startsPerMinute {startsPerMinute}、queue {queue}",
    "none": "なし",
    "never": "なし",
    "Status: {status}": "状態: {status}",
    "Status: {status} ({reason})": "状態: {status} ({reason})",
    "{starts} starts, {missed} missed, {skipped} skipped, last start {last}":
        "開始 {starts} 回、取りこぼし {missed} 回、スキップ {skipped} 回、最終開始 {last}",
    "Trigger {name}": "トリガー {name}",
    "Owner: {owner}": "所有者: {owner}",
    "Kind: {kind}": "種別: {kind}",
    "Filter: {filter}": "フィルタ: {filter}",
    "Script: {script}": "スクリプト: {script}",
    "Arguments: {arguments}": "引数: {arguments}",
    "Policy: {policy}": "ポリシー: {policy}",
    "Stats: {stats}": "統計: {stats}",
    "Last error: {error}": "最後のエラー: {error}",
    "Triggers...": "トリガー...",
    "+ New trigger...": "+ 新しいトリガー...",
    "Back to scripts": "スクリプトに戻る",
    "Pick a trigger.": "トリガーを選んでください。",
    "Enable": "有効にする",
    "Enable trigger": "トリガーを有効にする",
    "Enable trigger {name}? It runs {script} with: {declaration}":
        "トリガー {name} を有効にしますか? {script} を次で実行します: {declaration}",
    "Disable": "無効にする",
    "Remove trigger": "トリガーを削除",
    "Remove trigger {name}?": "トリガー {name} を削除しますか?",
    "Back to triggers": "トリガーに戻る",
    "Endbot: triggers": "Endbot: トリガー",
    "Pick a script for a new trigger.": "新しいトリガーで実行するスクリプトを選んでください。",
    "{name}: new trigger": "{name}: 新しいトリガー",
    "Event kind": "イベント種別",
    "Choose": "選ぶ",
    "Add trigger": "トリガーを追加",
    "{name}: {kind} trigger": "{name}: {kind} のトリガー",
})

# One grammar for placement, look, entities and faces (#306 E).
JA.update({
    "Give the dimension once: in <dimension>": "ディメンションの指定は 1 回だけにしてください: in <dimension>",
    "Spawn syntax: at <x> <y> <z> [facing <yaw> <pitch>|<player>|<x> <y> <z>] [in <dimension>]":
        "spawn の書き方: at <x> <y> <z> [facing <yaw> <pitch>|<player>|<x> <y> <z>] [in <dimension>]",
    "facing takes <yaw> <pitch>, a player or <x> <y> <z>":
        "facing には <yaw> <pitch>、プレイヤー、<x> <y> <z> のどれかを指定してください",
    "Spawn accepts no arguments or: at <player>, at <x> <y> <z> ...":
        "spawn は引数なしか at <player>、at <x> <y> <z> ... で使います",
    "spawn at me requires a player command source": "spawn at me はプレイヤーだけが使えます",
    "facing me requires a player command source": "facing me はプレイヤーだけが使えます",
    "look at me requires a player command source": "look at me はプレイヤーだけが使えます",
    "look at <player> or @<entity> turns once toward where it is now; it does not follow.":
        "look at <player> と @<entity> は、その時点の相手の位置に一度だけ向きます。追いかけ続けることはありません。",
    "Or look at x y z, a player or @entity (overrides the sliders; ~ is relative to the Bot)":
        "または look at x y z、プレイヤー、@エンティティ (スライダーより優先。~ は Bot からの相対)",
    "entities lists a type: @<type>; entity @<id|nearest> shows one entity":
        "entities は @<type> で種類を指定します。1 体だけを見るには entity @<id|nearest> を使ってください",
    "Use entities [@<type>] [limit <1-64>]": "entities [@<type>] [limit <1-64>] の形で指定してください",
    "Lists non-player entities within 16 blocks, nearest first, with their id and distance.":
        "16ブロック以内のプレイヤー以外のエンティティを、近い順に id と距離つきで表示します。",
    "@<type> lists that type alone; limit sets how many, 10 without it.":
        "@<type> を付けるとその種類だけを表示します。limit で件数を指定します (省略すると 10 件)。",
    "Chat names the first 10 and counts the rest; a script gets them all.":
        "チャットには最初の 10 件を表示し、残りは件数だけを示します。スクリプトにはすべて渡します。",
    "List entities by type...": "種類を指定してエンティティを一覧表示...",
    "Entity type (blank lists every type)": "エンティティの種類 (空欄ならすべての種類)",
    "How many to list, 1-64 (blank is 10)": "表示する件数、1-64 (空欄なら 10)",
    "Enter one entity type": "エンティティの種類を1つ入力してください",
    "Enter how many to list, from 1 to 64": "表示する件数を 1 から 64 で入力してください",
    "facing takes angles, a player or a point; in names the dimension.":
        "facing には角度、プレイヤー、座標のどれかを指定します。in でディメンションを指定します。",
})


JA.update({
    "/botask is available only to players": "/botask はプレイヤーだけが使えます",
    "natural-language commands are not enabled on this server": "このサーバーでは自然言語コマンドは有効ではありません",
    "scripting is not enabled on this server": "このサーバーではスクリプトは有効ではありません",
    "give /botask a sentence": "/botask に文を指定してください",
    "too many /botask requests; try again in a minute": "/botask の要求が多すぎます。1分後に試してください",
    "wait for your previous /botask request": "前の /botask の要求が終わるまで待ってください",
    "no online Bot is yours to control": "操作できるオンラインの Bot はありません",
    "the Bot list could not be read; try again later": "Bot 一覧を読めませんでした。後で試してください",
    "/botask is unavailable on this server; ask the operator":
        "このサーバーでは /botask を使えません。オペレーターに聞いてください",
    "the sentence is too long; use at most 200 characters": "文が長すぎます。200文字以内にしてください",
    "too many Bots are yours to control": "操作できる Bot が多すぎます",
    "I can turn one sentence into one Bot action; use /botscript run chain or plain /bot commands":
        "一文から Bot の動作を1つだけコマンドにできます。/botscript run chain か、通常の /bot コマンドを使ってください",
    "I could not find a supported Bot action; use /botscript run chain or plain /bot commands":
        "対応する Bot の動作を見つけられませんでした。/botscript run chain か、通常の /bot コマンドを使ってください",
    "which Bot? Name one: {bots}": "どの Bot ですか? 名前を指定してください: {bots}",
    "no online Bot you may control has that name; online: {bots}":
        "その名前の、操作できるオンラインの Bot はいません。オンライン: {bots}",
    "{bot} has no items": "{bot} はアイテムを持っていません",
    "{bot} has no item like that": "{bot} はそのようなアイテムを持っていません",
    "nothing {bot} can hit is nearby": "近くに {bot} が殴れるものはありません",
    "nothing like that is near {bot}": "そのようなものは {bot} の近くにありません",
    "I could not tell which block to mine": "どのブロックを掘るかわかりませんでした",
    "the sentence has more than one count": "文に個数が2つ以上あります",
    "the sentence has more than one interval": "文に間隔が2つ以上あります",
    "an interval needs a hit count": "間隔には hit の回数が必要です",
    "that number is outside the supported range": "その数は対応する範囲外です",
    "only hit can use an interval": "間隔を使えるのは hit だけです",
    "I could not tell which way to walk: forward, back, left or right":
        "歩く向きがわかりませんでした。forward、back、left、right のどれかを指定してください",
    "I could not tell how long or until when to wait": "待つ時間か、いつまで待つかがわかりませんでした",
    "the answer could not be read": "回答を読み取れませんでした",
    "decimals are not supported; use whole numbers": "小数は使えません。整数を使ってください",
    "natural-language commands are not set up; ask the operator to save an API key":
        "自然言語コマンドは設定されていません。運営者に API キーの保存を依頼してください",
    "the API key was rejected; ask the operator to replace it":
        "API キーが拒否されました。運営者に交換を依頼してください",
    "the language service is busy; try again later": "言語サービスが混み合っています。後で試してください",
    "the language service refused the request": "言語サービスに要求を拒否されました",
    "the language service is unavailable; try again later": "言語サービスを利用できません。後で試してください",
    "the language service answer could not be read": "言語サービスの回答を読み取れませんでした",
    "Thinking...": "考えています...",
    "the request could not be completed; try again later": "要求を完了できませんでした。後で試してください",
    "could not read the Bot's surroundings": "Bot の周囲を読み取れませんでした",
    "Which did you mean?": "どれのことですか?",
    "\"{sentence}\": {reason}": "「{sentence}」: {reason}",
    "\"{sentence}\"": "「{sentence}」",
    "Running {command}": "{command} を実行します",
    "{text}": "{text}",
    "I could not make a plan that works: {problem}": "実行できる計画を作れませんでした: {problem}",
    "Already done.": "すでにできています。",
    "Run this plan?": "この計画を実行しますか?",
})
CATALOGS: dict[str, dict[str, str]] = {"ja": JA}
