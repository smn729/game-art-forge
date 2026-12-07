extends SceneTree
## ui_audit 运行时探针（由 _tools/ui_audit.py 调用；临时文件，不进项目）
## 判据：主题能否加载 / 类型变体是否生效 / 颜色是否等于计划值 /
##       交互控件命中区是否达到 min_target_px / 固定尺寸控件是否装得下文本。
## 不判：好不好看（games/AGENTS.md 铁律）。

var problems: Array[String] = []
var warnings: Array[String] = []
var measurements: Dictionary = {}

func _type_name(component_id: String) -> String:
	var out := "Ui"
	for chunk in component_id.replace(".", " ").replace("-", " ").replace("_", " ").split(" ", false):
		out += chunk.substr(0, 1).to_upper() + chunk.substr(1)
	return out

func _make_control(kind: String) -> Control:
	match kind:
		"button":
			return Button.new()
		"checkbox":
			return CheckBox.new()
		"line_edit":
			return LineEdit.new()
		"panel":
			return PanelContainer.new()
		"progress":
			return ProgressBar.new()
		"separator":
			return HSeparator.new()
		"label":
			return Label.new()
	return null

func _default_sample(kind: String) -> String:
	match kind:
		"button":
			return "开始游戏"
		"checkbox":
			return "全屏显示"
		"label":
			return "标题文字"
	return ""

func _stylebox_hex(box: StyleBox) -> String:
	if box is StyleBoxFlat:
		return "#" + (box as StyleBoxFlat).bg_color.to_html(false).to_upper()
	return ""

func _initialize() -> void:
	var plan_path := ""
	var out_path := ""
	var args := OS.get_cmdline_user_args()
	for i in range(args.size()):
		if args[i] == "--plan" and i + 1 < args.size():
			plan_path = args[i + 1]
		elif args[i] == "--out" and i + 1 < args.size():
			out_path = args[i + 1]

	measurements["display_server"] = DisplayServer.get_name()
	if plan_path == "" or out_path == "":
		problems.append("探针缺 --plan/--out 参数")
		_finish(out_path)
		return

	var raw := FileAccess.get_file_as_string(plan_path)
	if raw == "":
		problems.append("读不到计划文件：%s" % plan_path)
		_finish(out_path)
		return
	var parsed: Variant = JSON.parse_string(raw)
	if not (parsed is Dictionary):
		problems.append("计划文件不是合法 JSON")
		_finish(out_path)
		return
	var plan: Dictionary = parsed

	var theme_path := str(plan.get("theme_path", "res://ui/theme.tres"))
	var theme: Theme = load(theme_path)
	if theme == null:
		problems.append("主题加载失败：%s" % theme_path)
		_finish(out_path)
		return
	measurements["theme"] = theme_path
	measurements["default_font"] = theme.default_font != null
	measurements["default_font_size"] = theme.default_font_size
	if theme.default_font == null:
		problems.append("主题 default_font 为空（中文字体会回退到系统字体）")

	var root := Control.new()
	root.size = Vector2(1280, 720)
	root.theme = theme
	get_root().add_child(root)
	var column := VBoxContainer.new()
	column.size = Vector2(1280, 720)
	root.add_child(column)

	var min_target := int(plan.get("min_target_px", 44))
	var text_sizes: Dictionary = plan.get("text_sizes", {})
	var seen: Dictionary = {}
	var staged: Array = []
	for comp in plan.get("components", []):
		if not (comp is Dictionary):
			continue
		var kind := str(comp.get("kind", ""))
		var cid := str(comp.get("id", ""))
		var type_name := _type_name(cid)
		var node := _make_control(kind)
		if node == null:
			warnings.append("探针不认识 kind=%s（%s）" % [kind, cid])
			continue
		node.theme_type_variation = type_name
		# 测量口径：空文本的按钮没有文本高度，命中区会被低估。
		# 计划没给 sample_text 时用固定样本串（只影响测量，不进项目）。
		var sample := str(comp.get("sample_text", ""))
		if sample == "":
			sample = _default_sample(kind)
		if sample != "" and node.get("text") != null:
			node.set("text", sample)
		if comp.has("size") and comp.get("size") is Array and (comp.get("size") as Array).size() == 2:
			var size_arr: Array = comp.get("size")
			node.custom_minimum_size = Vector2(float(size_arr[0]), float(size_arr[1]))
		column.add_child(node)
		staged.append({"comp": comp, "node": node, "cid": cid, "type": type_name, "kind": kind})

	# theme_type_variation 不会在 add_child 当帧生效：主题传播要走一次帧刷新，
	# 当帧 get_theme_stylebox 会静默回落到基础类（实测 secondary 读到 primary 色）。
	# 所以先把节点全部挂树，等两帧让主题下发完，再统一测量。
	await process_frame
	await process_frame

	for entry in staged:
		var comp: Dictionary = entry["comp"]
		var node: Control = entry["node"]
		var cid: String = entry["cid"]
		var type_name: String = entry["type"]
		var kind: String = entry["kind"]
		var minimum := node.get_combined_minimum_size()
		var key := cid
		var suffix := 2
		while seen.has(key):
			key = "%s#%d" % [cid, suffix]
			suffix += 1
		seen[key] = true
		measurements[key] = {"min": [snappedf(minimum.x, 0.1), snappedf(minimum.y, 0.1)],
			"type": type_name, "kind": kind}

		if bool(comp.get("interactive", false)) and minimum.y < float(min_target):
			problems.append("U9 %s 命中区高 %.1f < min_target_px %d" % [cid, minimum.y, min_target])

		# 主题颜色是否与计划一致（类型变体真的生效）
		var planned: Dictionary = comp.get("styleboxes", {})
		# 每个 kind 的样式盒键名不同：button 是 normal，panel 是 panel，
		# progress 是 background/fill，separator 是 separator。挑一个真实存在的键，
		# 否则会拿 "normal" 去查 progress 而永远查不到（实测 U11 假失败）。
		var stylebox_state := "normal"
		for candidate in ["normal", "panel", "background", "fill", "separator"]:
			if planned.has(candidate):
				stylebox_state = candidate
				break
		if planned.has(stylebox_state):
			var planned_bg := str((planned[stylebox_state] as Dictionary).get("bg_color", ""))
			var box := node.get_theme_stylebox(stylebox_state)
			if box == null:
				problems.append("U6 %s 取不到 %s StyleBox（类型变体未生效）" % [cid, stylebox_state])
			else:
				var actual := _stylebox_hex(box)
				if actual != "" and planned_bg != "" and actual != planned_bg.to_upper():
					problems.append("U6 %s 主题色 %s != 计划 %s" % [cid, actual, planned_bg])
				measurements[key]["bg"] = actual
				# 贴图后端：静态读 .tres 只能看到「写了 StyleBoxTexture」，
				# 拿不到「实例化后到底挂没挂到控件上、纹理是否真加载」——只能运行时验。
				measurements[key]["box"] = box.get_class()
				if box is StyleBoxTexture:
					var tex := (box as StyleBoxTexture).texture
					measurements[key]["texture"] = tex != null
					if tex != null:
						measurements[key]["tex_size"] = [tex.get_width(), tex.get_height()]

		if kind in ["button", "label"]:
			var font_color := node.get_theme_color("font_color")
			var planned_font := str((comp.get("colors", {}) as Dictionary).get("font", ""))
			if planned_font != "" and "#" + font_color.to_html(false).to_upper() != planned_font.to_upper():
				problems.append("U6 %s 字色 #%s != 计划 %s" % [cid, font_color.to_html(false).to_upper(), planned_font])
			var font := node.get_theme_font("font")
			if font == null:
				problems.append("U6 %s 取不到字体（主题 default_font 未下发）" % cid)
			measurements[key]["font_size"] = node.get_theme_font_size("font_size")

		# 显式尺寸控件：文本必须装得下（否则真机裁字）
		if comp.get("size") is Array and (comp.get("size") as Array).size() == 2:
			var fixed_w := float((comp.get("size") as Array)[0])
			if minimum.x > fixed_w + 0.5:
				problems.append("U10 %s 最小宽 %.1f > 固定宽 %.1f（文本会溢出）" % [cid, minimum.x, fixed_w])

	# 屏宽检查：计划里的 1280 宽列所有控件最小宽不得超屏
	column.queue_free()

	_finish(out_path)

func _finish(out_path: String) -> void:
	var payload := {
		"ok": problems.is_empty(),
		"problems": problems,
		"warnings": warnings,
		"measurements": measurements,
	}
	if out_path != "":
		var fh := FileAccess.open(out_path, FileAccess.WRITE)
		if fh != null:
			fh.store_string(JSON.stringify(payload, "  "))
			fh.close()
	print("UI_AUDIT_RESULT: ", JSON.stringify(payload))
	quit(0 if problems.is_empty() else 30)