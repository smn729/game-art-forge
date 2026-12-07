extends SceneTree
## 逐个加载 .tscn，报告能否正常实例化。
##
## 为什么用真加载而不是静态分析：.tscn 的语法错误、ExtResource 路径失效、
## theme_type_variation 指向不存在的类型，都只有引擎自己说了算。
##
## 用法（由 art_screen.py 调用）：
##   godot.sh --headless --path <game> --script res://<this>.gd -- --out x.json scenes/ui/main.tscn ...
##
## 输出：{"scenes": [{"path": "...", "ok": bool, "error": "..."}]}

func _init() -> void:
	var out_path := ""
	var paths: Array = []
	var args := OS.get_cmdline_user_args()
	var i := 0
	while i < args.size():
		if args[i] == "--out" and i + 1 < args.size():
			out_path = args[i + 1]
			i += 2
			continue
		paths.append(str(args[i]))
		i += 1

	var rows: Array = []
	for path in paths:
		var row := {"path": path, "ok": false, "error": ""}
		if not ResourceLoader.exists(path):
			row["error"] = "ResourceLoader.exists = false"
			rows.append(row)
			continue
		var res = ResourceLoader.load(path)
		if res == null:
			row["error"] = "load 返回 null"
			rows.append(row)
			continue
		# PackedScene 必须能实例化——只加载不实例化会漏掉子节点的构造失败
		if res is PackedScene:
			var inst = res.instantiate()
			if inst == null:
				row["error"] = "instantiate 返回 null"
				rows.append(row)
				continue
			# 实例化后检查有没有挂上主题
			var themed := _find_theme(inst)
			row["theme_attached"] = themed
			# 变体是否真的注册了基础类——没注册就会静默回落，配色全错且不报错。
			# 必须显式把根节点的主题传下去：实例化后没进树，Control.theme 不会沿
			# 父链继承，直接用 node.theme 会一律读到 null 而误报（踩过）。
			var scene_theme: Theme = _find_theme_node(inst)
			var bad_variants: Array = []
			if scene_theme != null:
				_collect_variants(inst, scene_theme, bad_variants)
			row["bad_variants"] = bad_variants
			row["themed_nodes"] = _count_variants(inst)
			inst.free()
		row["ok"] = true
		rows.append(row)

	var payload := {"scenes": rows}
	if out_path != "":
		var fh := FileAccess.open(out_path, FileAccess.WRITE)
		if fh != null:
			fh.store_string(JSON.stringify(payload, "  "))
			fh.close()
	print("SCREEN_CHECK_DONE")
	quit(0)


func _find_theme_node(node: Node) -> Theme:
	if node is Control and node.theme != null:
		return node.theme
	for child in node.get_children():
		var found := _find_theme_node(child)
		if found != null:
			return found
	return null


func _collect_variants(node: Node, theme: Theme, bad: Array) -> void:
	if node is Control:
		var variation: StringName = node.theme_type_variation
		if variation != &"":
			if theme.get_type_variation_base(variation) == &"":
				bad.append(str(variation))
	for child in node.get_children():
		_collect_variants(child, theme, bad)


func _count_variants(node: Node) -> int:
	var total := 0
	if node is Control and node.theme_type_variation != &"":
		total += 1
	for child in node.get_children():
		total += _count_variants(child)
	return total


func _find_theme(node: Node) -> bool:
	if node is Control and node.theme != null:
		return true
	for child in node.get_children():
		if _find_theme(child):
			return true
	return false
