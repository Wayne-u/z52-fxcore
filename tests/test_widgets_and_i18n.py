"""Host unit & C runtime tests for Batch 6b declarative widgets, bilingual i18n, and ViewStack rendering."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from features import REGISTRY
from tests.helpers import compile_and_run_host_c
from z52patch.image import ROOT
from z52patch.menu_gen import allocate_menu_items
from z52patch.ui_schema import (
    AssetManagerWidget,
    ChoiceWidget,
    ListWidget,
    PageSpec,
    PanelRowSpec,
    PanelWidget,
    Text,
    ToggleWidget,
    c120_face2_glyphs,
)


class TestUiSchemaAndBilingualValidation(unittest.TestCase):
    def test_all_registered_features_use_declarative_pagespec_and_valid_bilingual_text(self) -> None:
        all_specs: list[PageSpec] = []
        owners: list[str] = []
        for name, feat_cls in REGISTRY.items():
            feat = feat_cls()
            for spec in feat.menu_items():
                self.assertIsInstance(
                    spec, PageSpec, f"Feature '{name}' menu item '{spec.id}' must be migrated to PageSpec"
                )
                all_specs.append(spec)
                owners.append(name)

        self.assertEqual(len(all_specs), 13)
        # No duplicate page IDs across all features, and deterministic allocation succeeds
        alloc = allocate_menu_items(all_specs, feature_owners=owners)
        self.assertEqual(len(alloc), 13)
        self.assertEqual(len({a["id"] for a in alloc}), 13)

        # Every menu item has non-empty bilingual title (zh & en)
        for a in alloc:
            self.assertTrue(a["title"])
            self.assertTrue(a["title_zh"])

    def test_schema_rejects_invalid_bilingual_text_and_duplicate_ids(self) -> None:
        # Empty zh or en rejected
        with self.assertRaises(ValueError):
            Text("", "English")
        with self.assertRaises(ValueError):
            Text("中文", "")
        # > 24 UTF-16 code units rejected (C1.20 fw_text_store_utf8 51 B buffer limit)
        with self.assertRaises(ValueError):
            Text("A" * 25, "OK")
        with self.assertRaises(ValueError):
            Text("OK", "B" * 25)
        # Characters missing from C1.20 face[2] rejected when ROM is present
        if c120_face2_glyphs() is not None:
            with self.assertRaises(ValueError):
                Text("伪色", "False color")  # '伪' is missing from C1.20 face[2]
            with self.assertRaises(ValueError):
                Text("类型 < 关 >", "Type < OFF >")  # '<' is missing from C1.20 face[2]
        # Duplicate panel row IDs rejected
        v2 = (Text("关", "OFF"), Text("开", "ON"))
        with self.assertRaises(ValueError):
            PanelWidget(
                rows=(
                    PanelRowSpec("dup", Text("类型", "Type"), v2, "g0", "s0"),
                    PanelRowSpec("dup", Text("强度", "Strength"), v2, "g1", "s1"),
                ),
                get_fn="g",
                get_short_label_fn="sl",
            )
        # Invalid row kind / value count rejected
        with self.assertRaises(ValueError):
            PanelRowSpec("bad_kind", Text("强度", "Strength"), v2, "g0", "s0", kind="bogus")
        with self.assertRaises(ValueError):
            PanelRowSpec("too_few", Text("强度", "Strength"), (Text("关", "OFF"),), "g0", "s0")
        # Duplicate page IDs rejected by allocate_menu_items
        p1 = PageSpec(
            id="dup_page",
            title=Text("测试", "Test"),
            widget=ToggleWidget((Text("关闭", "OFF"), Text("开启", "ON")), "g", "p"),
            target="video",
            after_stock_row=7,
        )
        with self.assertRaises(ValueError):
            allocate_menu_items([p1, p1])


class TestWidgetsAndI18nHostRuntime(unittest.TestCase):
    @unittest.skipUnless(shutil.which("clang"), "Host clang required")
    def test_choice_panel_list_asset_mgr_and_utf8_ellipsis_runtime(self) -> None:
        harness = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

extern uint8_t g_ui_ram_buf[0x4000];
uint8_t g_ui_ram_buf[0x4000] __attribute__((aligned(16)));
uint32_t g_rec_active_word = 0u;

static uint32_t g_lang = 1u; /* 1=EN, 8=ZH */
uint32_t z52_ui_effective_lang(void) { return g_lang; }

#include "z52_widgets.h"

/* Stubs for FS used by AssetManagerWidget */
static uint32_t g_mock_mount_gen = 1u;
int z52_fs_is_mounted(void) { return (g_mock_mount_gen & 1u) != 0u; }
uint32_t z52_fs_mount_gen(char drive) { (void)drive; return g_mock_mount_gen; }
int32_t z52_fs_mkdir_p(const char *p, char d) { (void)p; (void)d; return 0; }
int32_t z52_fs_list_dir(
    const char *dir, const char *ext, z52_fs_dir_item_t *out, uint32_t max_items, uint32_t *out_cnt, char *out_drive) {
    (void)dir; (void)ext;
    assert(max_items >= 3u);
    strcpy(out[0].name, "alpha_q_very_long_lut_filename_v1.cube");
    strcpy(out[1].name, "beta_warm_2383.cube");
    strcpy(out[2].name, "gamma_bw.cube");
    *out_cnt = 3u;
    *out_drive = 'A';
    return 0;
}

/* Mock Choice */
static uint32_t g_choice_val = 0u;
static uint32_t g_choice_picks = 0u;
static uint32_t mock_choice_get(void) { return g_choice_val; }
static void mock_choice_pick(uint32_t v) { g_choice_val = v; g_choice_picks++; }

static const z52_bilingual_text_t k_choice_opts[3] = {
    {"关闭", "OFF"}, {"ARRI IRE", "ARRI IRE"}, {"SmallHD IRE", "SmallHD IRE"}
};
static const z52_bilingual_text_t k_choice_shorts[3] = {
    {"关", "OFF"}, {"ARRI", "ARRI"}, {"SmHD", "SmHD"}
};
static const z52_ui_row_bar_t k_choice_bars[3] = {
    {Z52_UI_BAR_SEGMENTS, 1u, 3u, 0u},
    {Z52_UI_BAR_SEGMENTS, 2u, 3u, 0u},
    {Z52_UI_BAR_SEGMENTS, 3u, 3u, 0u},
};
static const z52_widget_choice_t k_choice_w = {
    {"曝光色彩", "False color"}, k_choice_opts, k_choice_shorts, 3u, mock_choice_get, mock_choice_pick, NULL, {NULL, NULL}, k_choice_bars
};

/* Mock Panel composed of 2 declarative Row Controls (Radio + Stepper with disabled guard) */
static uint32_t g_panel_type = 1u;
static int32_t g_panel_val = 1;
static uint32_t g_panel_tog = 0u;
static uint8_t g_panel_row1_disabled = 0u;
static uint32_t mock_panel_type_get(void) { return g_panel_type; }
static void mock_panel_type_set(uint32_t v) { g_panel_type = v; }
static uint32_t mock_panel_val_get(void) { return (uint32_t)g_panel_val; }
static void mock_panel_val_set(uint32_t v) { g_panel_val = (int32_t)v; }
static uint32_t mock_panel_tog_get(void) { return g_panel_tog; }
static void mock_panel_tog_set(uint32_t v) { g_panel_tog = v ? 1u : 0u; }
static uint8_t mock_panel_row1_is_disabled(void) { return g_panel_row1_disabled; }
static const char *mock_panel_short(uint32_t v) { (void)v; return "W 1/2"; }
static const z52_bilingual_text_t k_panel_type_vals[3] = {
    {"关", "OFF"}, {"白柔", "White"}, {"黑柔", "Black"}
};
static const z52_bilingual_text_t k_panel_str_vals[3] = {
    {"1/4", "1/4"}, {"1/2", "1/2"}, {"1", "1"}
};
static const z52_panel_row_desc_t k_panel_rows[3] = {
    {{"类型", "Type"}, k_panel_type_vals, Z52_PANEL_ROW_RADIO, 3u, {0u, 0u}, mock_panel_type_get, mock_panel_type_set, NULL},
    {{"强度", "Strength"}, k_panel_str_vals, Z52_PANEL_ROW_STEPPER, 3u, {0u, 0u}, mock_panel_val_get, mock_panel_val_set, mock_panel_row1_is_disabled},
    {{"启用预览", "Preview"}, NULL, Z52_PANEL_ROW_TOGGLE, 2u, {0u, 0u}, mock_panel_tog_get, mock_panel_tog_set, NULL},
};
static const z52_widget_panel_t k_panel_w = {
    {"柔光滤镜", "Mist filter"}, k_panel_rows, NULL, 3u, 0u, mock_panel_val_get, mock_panel_short
};

/* Mock standalone FilePicker (independent of AssetManager) */
static uint32_t g_fp_picked_cnt = 0u;
static char g_fp_picked_name[32] = {0};
static z52_view_result_t mock_fp_picked(
    uint32_t idx, const z52_fs_dir_item_t *item, char drive, const void *user_ctx) {
    (void)idx; (void)drive; (void)user_ctx;
    g_fp_picked_cnt++;
    if (item) z52_ui_strlcpy(g_fp_picked_name, item->name, sizeof(g_fp_picked_name));
    z52_view_result_t r = {0};
    r.op = Z52_VIEW_RES_POP;
    r.dirty_mask = Z52_VIEW_DIRTY_FULL;
    return r;
}
static const z52_widget_file_picker_t k_fp_w = {
    {"选择配置", "Pick preset"}, "PRESETS", ".cfg", mock_fp_picked, NULL
};

/* Mock Multi-Layer AssetManager */
static uint8_t g_slot_occ[17] = {0};
static uint32_t g_import_calls = 0u;
static uint32_t g_delete_calls = 0u;
static int mock_am_info(uint32_t s, char *buf, uint32_t cap) {
    if (!g_slot_occ[s]) return 0;
    if (buf && cap > 0u) z52_ui_strlcpy(buf, "ExistingLUT", cap);
    return 1;
}
static int32_t mock_am_import(const z52_fs_dir_item_t *it, char drv, uint32_t s, uint32_t opt) {
    (void)it; (void)drv; (void)opt;
    g_slot_occ[s] = 1u;
    g_import_calls++;
    return 0;
}
static int32_t mock_am_delete(uint32_t s) {
    g_slot_occ[s] = 0u;
    g_delete_calls++;
    return 0;
}
static const z52_import_option_t k_am_opts[2] = {
    {"N-Log", 0u, "N-Log"},
    {"S-Log3", 1u, "S-Log3"},
};
static const z52_asset_mgr_desc_t k_am_desc = {
    .import_dir = "IMPORT\\PHOTO",
    .ext_filter = ".cube",
    .slot_min = 1u,
    .slot_max = 16u,
    .get_slot_info = mock_am_info,
    .import_file = mock_am_import,
    .delete_slot = mock_am_delete,
    .option_title = "Source Log",
    .option_title_zh = "源 Log",
    .options = k_am_opts,
    .option_count = 2u,
};
static const z52_widget_asset_mgr_t k_am_w = {
    {"导入照片 LUT", "Import Photo LUT"}, &k_am_desc
};

static int send_evt(z52_view_stack_t *vs, uint32_t fw_evt, int16_t delta, void *ctx) {
    const z52_view_frame_t *top = z52_view_current(vs);
    assert(top != NULL);
    z52_ui_action_t act;
    assert(z52_view_normalize_fw_event(fw_evt, delta, vs->domain, vs->session_gen, top->page_gen, vs->bound_mount_gen, &act));
    int rc = z52_view_dispatch_event(vs, &act, vs->bound_mount_gen, ctx);
    z52_widget_post_dispatch(vs, ctx);
    return rc;
}

int main(void) {
    z52_view_stack_t *vs = z52_ui_view_stack();
    z52_ui_view_snapshot_t snap;
    char buf[64];

    /* 1. ChoiceWidget EN + ZH snapshot & single commit */
    z52_view_stack_init(vs, 1u, 'A', 1u, FW_LANG_EN);
    assert(z52_view_push(vs, &k_z52_widget_choice_page.base, 0u, (void *)&k_choice_w) == Z52_VIEW_OK);
    assert(z52_widget_build_top_snapshot(vs, FW_LANG_EN, &k_choice_w, &snap));
    assert(strcmp(snap.title, "False color") == 0);
    assert(snap.row_count == 3u && snap.checked_row == 0 && snap.stays_on_pick == 0u);
    assert(strcmp(z52_widget_choice_parent_value(&k_choice_w, FW_LANG_ZH, buf, sizeof(buf)), "关") == 0);
    assert(z52_widget_build_top_snapshot(vs, FW_LANG_ZH, &k_choice_w, &snap));
    assert(strcmp(snap.title, "曝光色彩") == 0);
    assert(strcmp(snap.format_row(vs, z52_view_current(vs), 0u, FW_LANG_ZH, buf, sizeof(buf), snap.row_ctx), "关闭") == 0);
    vs->frames[0].row = 2u;
    assert(send_evt(vs, Z52_FW_EVT_OK, 0, (void *)&k_choice_w) == Z52_VIEW_EVT_CONSUMED);
    assert(g_choice_val == 2u && g_choice_picks == 1u);

    /* 2. PanelWidget declarative Row Controls: Radio cyclic + Stepper clamped dial ADJUST */
    z52_view_stack_init(vs, 0u, 'A', 1u, FW_LANG_EN);
    assert(z52_view_push(vs, &k_z52_widget_panel_page.base, 0u, (void *)&k_panel_w) == Z52_VIEW_OK);
    assert(z52_widget_build_top_snapshot(vs, FW_LANG_EN, &k_panel_w, &snap));
    assert(snap.stays_on_pick == 1u && snap.intercepts_dial == 1u);
    assert(strcmp(snap.format_row(vs, z52_view_current(vs), 0u, FW_LANG_EN, buf, sizeof(buf), snap.row_ctx), "Type: White") == 0);
    assert(strcmp(snap.format_row(vs, z52_view_current(vs), 1u, FW_LANG_ZH, buf, sizeof(buf), snap.row_ctx), "强度: 1/2") == 0);
    vs->frames[0].row = 1u;
    assert(send_evt(vs, Z52_FW_EVT_MAIN_DIAL_R, 1, (void *)&k_panel_w) == Z52_VIEW_EVT_CONSUMED);
    assert(g_panel_val == 2);
    assert(send_evt(vs, Z52_FW_EVT_SUB_DIAL_L, 1, (void *)&k_panel_w) == Z52_VIEW_EVT_CONSUMED);
    assert(g_panel_val == 1);

    /* 3. Multi-layer AssetManager ViewStack: Home -> Files -> Options -> Slots -> Confirm -> Cancel -> Back restore */
    g_slot_occ[1] = 1u; /* Pre-occupy S01 to test overwrite confirm */
    z52_ui_ram()->active_lang = FW_LANG_ZH;
    z52_view_stack_init(vs, 0u, 'A', 1u, FW_LANG_ZH);
    assert(z52_view_push(vs, &k_z52_widget_am_home_page.base, 0u, (void *)&k_am_w) == Z52_VIEW_OK);
    assert(vs->depth == 1u);
    assert(z52_widget_build_top_snapshot(vs, FW_LANG_ZH, &k_am_w, &snap));
    assert(snap.row_count == 2u && snap.intercepts_back == 0u);
    assert(strcmp(snap.title, "导入照片 LUT") == 0);
    assert(strcmp(z52_widget_am_parent_value(&k_am_w, FW_LANG_ZH, buf, sizeof(buf)), "1/16") == 0);

    /* Push Layer 1: FileBrowser */
    assert(send_evt(vs, Z52_FW_EVT_OK, 0, (void *)&k_am_w) == Z52_VIEW_EVT_CONSUMED);
    assert(vs->depth == 2u);
    /* Move to row 2 (gamma_bw.cube) */
    vs->frames[1].row = 2u;
    /* Push Layer 2: ImportOptions */
    assert(send_evt(vs, Z52_FW_EVT_OK, 0, (void *)&k_am_w) == Z52_VIEW_EVT_CONSUMED);
    assert(vs->depth == 3u);
    assert(z52_widget_build_top_snapshot(vs, FW_LANG_ZH, &k_am_w, &snap));
    assert(strcmp(snap.title, "源 Log") == 0);
    /* Push Layer 3: TargetSlots (row 0 = S02 + New, row 1 = S01 ExistingLUT) */
    assert(send_evt(vs, Z52_FW_EVT_OK, 0, (void *)&k_am_w) == Z52_VIEW_EVT_CONSUMED);
    assert(vs->depth == 4u);
    vs->frames[3].row = 1u; /* Select occupied S01 */
    /* First OK enters in-place Confirm (depth stays 4, 0 commits!) */
    assert(send_evt(vs, Z52_FW_EVT_OK, 0, (void *)&k_am_w) == Z52_VIEW_EVT_CONSUMED);
    assert(vs->depth == 4u && vs->edit.mode == Z52_VIEW_EDIT_CONFIRM && g_import_calls == 0u);
    assert(z52_widget_build_top_snapshot(vs, FW_LANG_ZH, &k_am_w, &snap));
    assert(strstr(snap.format_row(vs, z52_view_current(vs), 1u, FW_LANG_ZH, buf, sizeof(buf), snap.row_ctx), "确认覆盖 S01?"));
    /* Left cancels confirm ONLY (stays at depth 4, 0 commits!) */
    assert(send_evt(vs, Z52_FW_EVT_LEFT, 0, (void *)&k_am_w) == Z52_VIEW_EVT_CONSUMED);
    assert(vs->depth == 4u && vs->edit.mode == Z52_VIEW_EDIT_NONE && g_import_calls == 0u);
    /* Left pops TargetSlots -> ImportOptions (depth 3) */
    assert(send_evt(vs, Z52_FW_EVT_LEFT, 0, (void *)&k_am_w) == Z52_VIEW_EVT_CONSUMED);
    assert(vs->depth == 3u);
    /* Left pops ImportOptions -> FileBrowser (depth 2) AND restores exact cursor row=2! */
    assert(send_evt(vs, Z52_FW_EVT_LEFT, 0, (void *)&k_am_w) == Z52_VIEW_EVT_CONSUMED);
    assert(vs->depth == 2u && z52_view_current(vs)->row == 2u);

    /* Now actually confirm overwrite on S01 -> 1 commit, unwinds to Home with bilingual status! */
    assert(send_evt(vs, Z52_FW_EVT_OK, 0, (void *)&k_am_w) == Z52_VIEW_EVT_CONSUMED); /* -> Options */
    assert(send_evt(vs, Z52_FW_EVT_OK, 0, (void *)&k_am_w) == Z52_VIEW_EVT_CONSUMED); /* -> Slots */
    vs->frames[3].row = 1u;
    assert(send_evt(vs, Z52_FW_EVT_OK, 0, (void *)&k_am_w) == Z52_VIEW_EVT_CONSUMED); /* -> Confirm */
    assert(send_evt(vs, Z52_FW_EVT_OK, 0, (void *)&k_am_w) == Z52_VIEW_EVT_CONSUMED); /* -> Commit & unwind */
    assert(g_import_calls == 1u && vs->depth == 1u);
    assert(z52_widget_build_top_snapshot(vs, FW_LANG_ZH, &k_am_w, &snap));
    assert(strcmp(snap.title, "已保存 S01") == 0);

    /* P0-1 regression: Moving cursor off confirming row (S01 -> S02) then pressing OK MUST NOT commit S01! */
    g_slot_occ[1] = 1u;
    g_slot_occ[2] = 1u;
    g_import_calls = 0u;
    z52_view_stack_init(vs, 0u, 'A', g_mock_mount_gen, FW_LANG_ZH);
    assert(z52_view_push(vs, &k_z52_widget_am_home_page.base, 0u, (void *)&k_am_w) == Z52_VIEW_OK);
    assert(send_evt(vs, Z52_FW_EVT_OK, 0, (void *)&k_am_w) == Z52_VIEW_EVT_CONSUMED); /* Files */
    assert(send_evt(vs, Z52_FW_EVT_OK, 0, (void *)&k_am_w) == Z52_VIEW_EVT_CONSUMED); /* Options */
    assert(send_evt(vs, Z52_FW_EVT_OK, 0, (void *)&k_am_w) == Z52_VIEW_EVT_CONSUMED); /* Slots: [0]=S03 +New, [1]=S01, [2]=S02 */
    vs->frames[3].row = 1u;
    assert(send_evt(vs, Z52_FW_EVT_OK, 0, (void *)&k_am_w) == Z52_VIEW_EVT_CONSUMED); /* Confirm S01 */
    assert(vs->edit.mode == Z52_VIEW_EDIT_CONFIRM && vs->edit.target_slot == 1u);
    /* Native cursor moves to row 2 (S02) and user presses OK -> cancels S01 confirm, enters S02 confirm, 0 commits! */
    vs->frames[3].row = 2u;
    assert(send_evt(vs, Z52_FW_EVT_OK, 0, (void *)&k_am_w) == Z52_VIEW_EVT_CONSUMED);
    assert(g_import_calls == 0u && vs->edit.mode == Z52_VIEW_EDIT_CONFIRM && vs->edit.target_slot == 2u);

    /* P0-2 regression: Card swap (mount_gen 1 -> 3) drops stale confirm with 0 commits and resets CARD_BOUND stack */
    g_mock_mount_gen = 3u;
    {
        const z52_view_frame_t *top = z52_view_current(vs);
        z52_ui_action_t act;
        assert(z52_view_normalize_fw_event(Z52_FW_EVT_OK, 0, vs->domain, vs->session_gen, top->page_gen, vs->bound_mount_gen, &act));
        assert(z52_view_dispatch_event(vs, &act, z52_fs_mount_gen('A'), (void *)&k_am_w) == Z52_VIEW_EVT_DROPPED_STALE);
        assert(g_import_calls == 0u && vs->depth == 0u);
    }
    g_mock_mount_gen = 1u;

    /* 4. P1-3 regression: UTF-8 codepoint-safe middle-ellipsis & strlcat in 51 B buffer */
    z52_ui_format_name("中文电影调色_q_超长名称测试2026.cube", buf, 51u, 16u, 1);
    assert(z52_ui_utf8_u16_len(buf) <= 16u && strlen(buf) < 51u);
    assert(strstr(buf, "...") != NULL && strstr(buf, "中文") != NULL && strstr(buf, "2026") != NULL);

    /* 20 Hanzi (60 UTF-8 bytes > 51 B cap): MUST ellipsize and preserve tail */
    z52_ui_format_name("一二三四五六七八九十甲乙丙丁戊己庚辛壬癸.cube", buf, 51u, 24u, 1);
    assert(strlen(buf) < 51u && strstr(buf, "...") != NULL && strstr(buf, "壬癸") != NULL);

    /* 25 Hanzi (75 UTF-8 bytes > 51 B cap): MUST ellipsize and preserve tail */
    z52_ui_format_name("一二三四五六七八九十甲乙丙丁戊己庚辛壬癸子丑寅卯辰.cube", buf, 51u, 24u, 1);
    assert(strlen(buf) < 51u && strstr(buf, "...") != NULL && strstr(buf, "卯辰") != NULL);

    /* strlcat must never leave an incomplete trailing UTF-8 byte sequence */
    z52_ui_strlcpy(buf, "S01    ", 12u); /* 7 bytes */
    z52_ui_strlcat(buf, "一二三四", 12u); /* 11 byte cap -> only 1 Hanzi (3 B) fits -> 10 B total */
    assert(strlen(buf) == 10u && strcmp(buf, "S01    一") == 0);

    /* 5. Segmented graphical bar helper (EN + ZH) & declarative ChoiceWidget confirm_prompt */
    z52_ui_format_bar(buf, sizeof(buf), 2u, 4u, 1u);
    assert(strcmp(buf, "[ # # - - ]") == 0);
    z52_ui_format_bar(buf, sizeof(buf), 3u, 3u, FW_LANG_ZH);
    assert(strcmp(buf, "[ ★ ★ ★ ]") == 0);
    {
        z52_widget_choice_t cfm_choice = k_choice_w;
        cfm_choice.confirm_prompt.zh = "确认重置?";
        cfm_choice.confirm_prompt.en = "Reset now?";
        g_choice_val = 0u;
        z52_ui_ram()->active_lang = FW_LANG_ZH;
        z52_view_stack_init(vs, 1u, 0, 0u, FW_LANG_ZH);
        assert(z52_view_push(vs, &k_z52_widget_choice_page.base, 1u, &cfm_choice) == Z52_VIEW_OK);
        vs->frames[0].row = 2u;
        z52_ui_action_t act;
        assert(z52_view_normalize_fw_event(Z52_FW_EVT_OK, 0, vs->domain, vs->session_gen, vs->frames[0].page_gen, 0u, &act));
        assert(z52_view_dispatch_event(vs, &act, 0u, &cfm_choice) == Z52_VIEW_EVT_CONSUMED);
        assert(vs->edit.mode == Z52_VIEW_EDIT_CONFIRM);
        assert(strcmp(z52_ui_confirm_get_prompt(), "确认重置?") == 0);
        assert(g_choice_val == 0u); /* Not committed until Yes */
        assert(z52_view_normalize_fw_event(Z52_FW_EVT_OK, 0, vs->domain, vs->session_gen, vs->frames[0].page_gen, 0u, &act));
        assert(z52_view_dispatch_event(vs, &act, 0u, &cfm_choice) == Z52_VIEW_EVT_CONSUMED);
        assert(g_choice_val == 2u && vs->edit.mode == Z52_VIEW_EDIT_NONE);
    }

    /* 7. Standalone & composed multi-widget tests: RowBars + Disabled + FilePicker + ViewStack nesting */
    {
        z52_ui_row_bar_t bar = {0};
        /* ChoiceWidget row_bars */
        z52_view_stack_init(vs, 1u, 'A', 1u, FW_LANG_EN);
        assert(z52_view_push(vs, &k_z52_widget_choice_page.base, 0u, (void *)&k_choice_w) == Z52_VIEW_OK);
        assert(z52_widget_build_top_snapshot(vs, FW_LANG_EN, &k_choice_w, &snap));
        assert(snap.get_row_bar != NULL);
        assert(snap.get_row_bar(2u, snap.row_ctx, &bar) == 1u);
        assert(bar.mode == Z52_UI_BAR_SEGMENTS && bar.value == 3u && bar.count == 3u);

        /* PanelWidget disabled row blocks dial adjust & marks bar.disabled = 1 */
        g_panel_val = 1;
        g_panel_row1_disabled = 1u;
        z52_view_stack_init(vs, 0u, 'A', 1u, FW_LANG_ZH);
        assert(z52_view_push(vs, &k_z52_widget_panel_page.base, 0u, (void *)&k_panel_w) == Z52_VIEW_OK);
        vs->frames[0].row = 1u;
        assert(z52_widget_build_top_snapshot(vs, FW_LANG_ZH, &k_panel_w, &snap));
        assert(snap.is_row_disabled != NULL && snap.is_row_disabled(1u, snap.row_ctx) == 1u);
        assert(snap.get_row_bar(1u, snap.row_ctx, &bar) == 1u && bar.disabled == 1u);
        assert(send_evt(vs, Z52_FW_EVT_MAIN_DIAL_R, 1, (void *)&k_panel_w) == Z52_VIEW_EVT_CONSUMED);
        assert(g_panel_val == 1); /* blocked while disabled */

        /* Row 2: Z52_PANEL_ROW_TOGGLE omits ON/OFF text and emits stock Z52_UI_BAR_TOGGLE */
        assert(strcmp(snap.format_row(vs, &vs->frames[0], 2u, FW_LANG_ZH, buf, sizeof(buf), snap.row_ctx), "启用预览") == 0);
        assert(strcmp(snap.format_row(vs, &vs->frames[0], 2u, FW_LANG_EN, buf, sizeof(buf), snap.row_ctx), "Preview") == 0);
        assert(snap.get_row_bar(2u, snap.row_ctx, &bar) == 1u && bar.mode == Z52_UI_BAR_TOGGLE && bar.value == 0u && bar.count == 2u);
        vs->frames[0].row = 2u;
        assert(send_evt(vs, Z52_FW_EVT_RIGHT, 0, (void *)&k_panel_w) == Z52_VIEW_EVT_CONSUMED);
        assert(g_panel_tog == 1u);
        assert(snap.get_row_bar(2u, snap.row_ctx, &bar) == 1u && bar.mode == Z52_UI_BAR_TOGGLE && bar.value == 1u);
        assert(send_evt(vs, Z52_FW_EVT_OK, 0, (void *)&k_panel_w) == Z52_VIEW_EVT_CONSUMED);
        assert(g_panel_tog == 0u);
        vs->frames[0].row = 1u;

        /* Compose Panel (Layer 0) -> standalone FilePicker (Layer 1) -> pick pops cleanly back to Layer 0 */
        assert(z52_ui_file_picker_scan(k_fp_w.dir, k_fp_w.ext_filter) == 3u);
        assert(z52_view_push(vs, &k_z52_widget_file_picker_page.base, 1u, (void *)&k_fp_w) == Z52_VIEW_OK);
        assert(vs->depth == 2u);
        assert(z52_widget_build_top_snapshot(vs, FW_LANG_ZH, &k_fp_w, &snap));
        assert(strcmp(snap.title, "选择配置") == 0 && snap.row_count == 3u && snap.intercepts_back == 1u);
        vs->frames[1].row = 1u;
        assert(send_evt(vs, Z52_FW_EVT_OK, 0, (void *)&k_fp_w) == Z52_VIEW_EVT_CONSUMED);
        assert(g_fp_picked_cnt == 1u && strcmp(g_fp_picked_name, "beta_warm_2383.cube") == 0);
        assert(vs->depth == 1u && vs->frames[0].row == 1u); /* Layer 0 cursor preserved */
        g_panel_row1_disabled = 0u;
    }

    printf("WIDGETS_I18N_ALL_OK\n");
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            mock_fw = td_p / "fw_api.h"
            mock_fw.write_text(
                "#ifndef FW_API_H\n#define FW_API_H\n#include <stdint.h>\n"
                "extern uint8_t g_ui_ram_buf[0x4000];\n"
                "extern uint32_t g_rec_active_word;\n"
                "#define Z52_UI_SHARED_RAM_VA   ((uint64_t)(uintptr_t)g_ui_ram_buf)\n"
                "#define Z52_UI_SHARED_RAM_SIZE 0x4000u\n"
                "#define FW_REC_ACTIVE_VA       ((uint64_t)(uintptr_t)&g_rec_active_word)\n"
                "#endif\n",
                encoding="utf-8",
            )
            src = td_p / "test_widgets.c"
            src.write_text(harness, encoding="utf-8")
            run = compile_and_run_host_c(
                self,
                [
                    ROOT / "runtime" / "ui" / "z52_view_stack.c",
                    ROOT / "runtime" / "ui" / "z52_widgets.c",
                    ROOT / "runtime" / "ui" / "widgets" / "choice.c",
                    ROOT / "runtime" / "ui" / "widgets" / "panel.c",
                    ROOT / "runtime" / "ui" / "widgets" / "list.c",
                    ROOT / "runtime" / "ui" / "widgets" / "confirm.c",
                    ROOT / "runtime" / "ui" / "widgets" / "file_picker.c",
                    ROOT / "runtime" / "ui" / "widgets" / "asset_mgr.c",
                    ROOT / "runtime" / "services" / "z52_str.c",
                    ROOT / "runtime" / "ui" / "z52_ui_kit.c",
                    src,
                ],
                include_dirs=[td_p, ROOT / "runtime" / "ui", ROOT / "runtime" / "services"],
                extra_flags=("-Wall", "-Wextra", "-Werror", "-DZ52_I18N_HOST_TEST"),
                work_dir=td_p,
                include_runtime=False,
                include_fw=False,
                exe_name="test_widgets",
            )
            self.assertIn("WIDGETS_I18N_ALL_OK", run.stdout)

    def test_static_single_feature_menu_build_links_cleanly(self) -> None:
        """P1-2 regression: static single-feature build of non-FS menu feature (false_color) must link with 0 undefs."""
        stock_eg = ROOT / "local" / "unpacked_z52" / "eg2270_0120i0.bi"
        if not stock_eg.is_file() or not shutil.which("clang"):
            self.skipTest("Stock EG or clang missing")
        from features.core.gate.feature import GateFeature
        from features.display.false_color.feature import FalseColorFeature
        from z52patch.builder import PatchBuilder

        with tempfile.TemporaryDirectory() as td:
            b = PatchBuilder()
            rep = b.build_features([GateFeature(), FalseColorFeature()], Path(td), "fc_static_test", dry_run=True)
            self.assertTrue(rep["dry_run"])
            self.assertEqual(len(rep["menu_items"]), 1)

    def test_adaptive_bar_png_generator_counts_2_to_8(self) -> None:
        """Adaptive small-block GRAY8 PNG generator supports arbitrary counts 2..8 with valid distinct PNGs."""
        import struct
        from z52patch.ui_bar_pngs import PNG_H, PNG_W, render_bar_png

        for cnt in range(2, 9):
            seen: set[bytes] = set()
            for val in range(0, cnt + 1):
                png = render_bar_png(1, val, cnt)
                self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
                w, h, bd, ct = struct.unpack(">IIBB", png[16:26])
                self.assertEqual((w, h, bd, ct), (PNG_W, PNG_H, 8, 0))
                seen.add(png)
            self.assertEqual(len(seen), cnt + 1, f"SEGMENTS count={cnt} must produce {cnt + 1} distinct PNGs")
            rad_seen = {render_bar_png(2, val, cnt) for val in range(cnt)}
            self.assertEqual(len(rad_seen), cnt, f"RADIO count={cnt} must produce {cnt} distinct PNGs")
            # RADIO val=0 (e.g. OFF) must light block 0 (distinct from all-dim SEGMENTS val=0)
            self.assertNotEqual(render_bar_png(2, 0, cnt), render_bar_png(1, 0, cnt))

        # Verify stock ROM 4-state RGBA menu toggle icons (0x1259..0x125C) referenced at runtime
        stock_eg = ROOT / "local" / "unpacked_z52" / "eg2270_0120i0.bi"
        if stock_eg.is_file():
            from z52patch.image import Image, MAIN_BYTES
            img = Image(stock_eg.read_bytes()[:MAIN_BYTES])
            tbl_va = 0x4316BEB8
            for iid in (0x1259, 0x125A, 0x125B, 0x125C):
                desc = img.read(tbl_va + iid * 24, 24)
                flags = struct.unpack_from("<H", desc, 0)[0]
                size = struct.unpack_from("<I", desc, 4)[0]
                ptr = struct.unpack_from("<Q", desc, 16)[0]
                hdr = img.read(ptr, 26)
                self.assertEqual(flags, 0, f"Stock toggle 0x{iid:04x} must be RGBA (flags=0)")
                self.assertGreater(size, 64)
                self.assertEqual(hdr[:8], b"\x89PNG\r\n\x1a\n")
                w, h, bd, ct = struct.unpack_from(">IIBB", hdr, 16)
                self.assertEqual((w, h, bd, ct), (96, 46, 8, 6))

    def test_panel_rows_clear_press_flash_bit_and_fsfr_uses_mode4(self) -> None:
        """Panel rows clear bit 12 (0x1000) to avoid Right-key 50ms flash; FSFR rows use mode-4 (0x2000)."""
        stock_eg = ROOT / "local" / "unpacked_z52" / "eg2270_0120i0.bi"
        if not stock_eg.is_file():
            self.skipTest("Stock EG missing")
        from features.photo.photo_fx.feature import PhotoFxFeature
        from features.video.nraw_opengate.feature import generate_vft_fsfr_header
        from firmware.z52_c120.symbols import FW_FUNCS
        from z52patch.image import Image, MAIN_BYTES
        from z52patch.menu_gen import generate_menu_tables_header

        self.assertEqual(FW_FUNCS["fw_widget_set_enabled"], 0x40402FFC)
        img = Image(stock_eg.read_bytes()[:MAIN_BYTES])
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            menu_h = td_p / "z52_menu_gen.h"
            generate_menu_tables_header(img, PhotoFxFeature().menu_items(), menu_h)
            menu_txt = menu_h.read_text(encoding="utf-8")
            # Panel rows have 0x102005 (bit 12 cleared: 0x101000 -> 0x100000 | 0x2000 | 0x05)
            self.assertIn("0x102005u", menu_txt)
            self.assertNotIn("0x103005u", menu_txt)
            # Panel transitions route Up/Down/OK/Touch through disabled-row-aware handlers (stay 0x6e2)
            self.assertIn("z52_menu_panel_up_custom", menu_txt)
            self.assertIn("z52_menu_panel_down_custom", menu_txt)
            self.assertIn("z52_menu_panel_ok_custom", menu_txt)

            fsfr_h = td_p / "z52_nraw_vft_fsfr_gen.h"
            generate_vft_fsfr_header(img, fsfr_h, fsfr_slot_base=220)
            fsfr_txt = fsfr_h.read_text(encoding="utf-8")
            # Custom FSFR rows must use mode-4 UTF-16LE (0x2000), not mode-2 (0x200)
            self.assertIn("0x103005u", fsfr_txt)
            self.assertNotIn("0x101205u", fsfr_txt)


if __name__ == "__main__":
    unittest.main()
