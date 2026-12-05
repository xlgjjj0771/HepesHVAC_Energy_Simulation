# -*- coding: utf-8 -*-
"""
湿空气焓湿计算
单屏界面: 室内 / 新风 / 进风 / 出风 四列状态点 + 底部机组负荷结果
  1. 空气状态参数 (各列全部参数) 随输入即时计算显示, 无需点击按钮
  2. 室内、新风、出风: 干球温度 + 单选指定的任意一个其余参数 -> 其他参数即时算出
  3. 进风: 默认由 新风/室内 按新风百分比自动混合; 取消勾选后可手动输入
  4. 冷热量计算需点击 "计算" 按钮: 全冷量/显冷量/潜冷量/显热比/除(加)湿量/焓差
     (自动判断制冷/供热; 输入变化后负荷结果自动清空, 需重新点击计算)
仅使用 Python 标准库 (tkinter), 运行: python psychro_gui.py
"""
import tkinter as tk
from tkinter import ttk, filedialog
from datetime import datetime
import os
from pathlib import Path
import sys
import zipfile
from xml.sax.saxutils import escape

import psychro

if not getattr(sys, "frozen", False):
    sys.path.append(str(Path(__file__).resolve().parents[1]))

from app.ui.localization import chinese_message, tk_notice  # noqa: E402
from app.ui.tk_task import export_file_task  # noqa: E402

ICON_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'HepesHVAC.ico')

KNOWN_PARAMS = ('湿球温度', '露点温度', '相对湿度', '含湿量', '比焓')
KNOWN_UNITS = {'湿球温度': ' (℃)', '露点温度': ' (℃)', '相对湿度': ' (%)',
               '含湿量': ' (g/Kg)', '比焓': ' (KJ/Kg)'}
OUTPUT_KEYS = ('湿球温度', '露点温度', '相对湿度', '含湿量', '比焓', '密度', '机器露点')
OUT_UNITS = {'密度': ' (Kg/M3)', '机器露点': ' (℃)'}


def write_xlsx(path, rows):
    """生成最小 xlsx (Office Open XML) 文件, 仅用标准库
    rows: 二维列表, 单元格为 str/int/float"""
    def cell(ref, val):
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return '<c r="%s"><v>%s</v></c>' % (ref, val)
        s = str(val)
        try:                                   # 纯数字文本写成数值单元格
            return '<c r="%s"><v>%s</v></c>' % (ref, float(s))
        except ValueError:
            return ('<c r="%s" t="inlineStr"><is><t xml:space="preserve">%s</t></is></c>'
                    % (ref, escape(s)))

    body = []
    for r, row in enumerate(rows, 1):
        cells = ''.join(cell(chr(64 + c) + str(r), v) for c, v in enumerate(row, 1))
        body.append('<row r="%d">%s</row>' % (r, cells))
    sheet = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
             '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
             '<sheetData>%s</sheetData></worksheet>' % ''.join(body))
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType='
        '"application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType='
        '"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType='
        '"application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '</Types>')
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument'
        '/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>')
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
        ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="湿空气焓湿计算" sheetId="1" r:id="rId1"/></sheets></workbook>')
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument'
        '/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '</Relationships>')
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml', content_types)
        z.writestr('_rels/.rels', rels)
        z.writestr('xl/workbook.xml', workbook)
        z.writestr('xl/_rels/workbook.xml.rels', wb_rels)
        z.writestr('xl/worksheets/sheet1.xml', sheet)


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title('湿空气焓湿计算')
        self.minsize(880, 380)
        self._busy = False        # 防止变量回写触发递归刷新
        self.res_vars = {}
        self.var_mode = tk.StringVar(value='')

        # 窗口图标: 使用 HepesHVAC.ico; 找不到时退回空白图标
        try:
            self.iconbitmap(ICON_FILE)
        except tk.TclError:
            self._blank_icon = tk.PhotoImage(width=1, height=1)
            self.iconphoto(True, self._blank_icon)

        grid = ttk.Frame(self, padding=(10, 8))
        grid.pack(fill='both', expand=True)

        defaults = {
            '室内': {'风量 (M3/H)': '4000', '干球温度': '23', '湿球温度': '17'},
            '新风': {'新风百分比 (%)': '20', '干球温度': '35', '湿球温度': '28.3'},
            '进风': {'大气压 (kPa)': '101.32'},
            '出风': {'出风风量 (M3/H)': '', '干球温度': '13', '湿球温度': '12'},
        }
        specs = (('室内', '风量 (M3/H)', 0), ('新风', '新风百分比 (%)', 2),
                 ('进风', '大气压 (kPa)', 4), ('出风', '出风风量 (M3/H)', 6))
        self.cols = {}
        for i, (name, header, c0) in enumerate(specs):
            self.cols[name] = self._build_column(
                grid, 0, c0, name, header, defaults[name], padx_first=(i > 0))

        # ---------- 表头输入框底色与联动 ----------
        # 经典 tk.Entry 直接设置底色: 风量/新风百分比/大气压 浅蓝, 出风风量 灰色只读
        BLUE, GRAY, GRAY_FG = '#cfe4ff', '#e4e4e4', '#777777'
        for name in ('室内', '新风', '进风'):
            self.cols[name]['data_entries'][0].configure(
                bg=BLUE, insertbackground='black')
        e_out = self.cols['出风']['data_entries'][0]
        e_out.configure(bg=GRAY, fg=GRAY_FG, disabledbackground=GRAY,
                        disabledforeground=GRAY_FG, state='disabled')
        self.cols['室内']['header'].trace_add('write', self._sync_out_vol)
        self._sync_out_vol()

        # ---------- 操作行 ----------
        ops = ttk.Frame(self, padding=(10, 4))
        ops.pack(fill='x')
        self.var_auto = tk.BooleanVar(value=True)
        ttk.Checkbutton(ops, text='进风由新风/室内自动混合', variable=self.var_auto,
                        command=self._toggle_auto).pack(side='left')
        btns = ttk.Frame(ops)
        btns.pack(side='left', padx=16, fill='x', expand=True)
        ttk.Button(btns, text='计算冷热量', command=self.do_calc).pack(fill='x')
        ttk.Button(btns, text='导出 Excel', command=self.do_export)\
            .pack(fill='x', pady=(4, 0))
        ttk.Button(ops, text='清 空', command=self.do_clear).pack(side='left')
        self._toggle_auto()

        # ---------- 底部结果行 ----------
        bot = ttk.Frame(self, padding=(10, 2, 10, 8))
        bot.pack(fill='x')
        self.res_vars = {}
        pairs = (('全制冷量 (Kw)', 0, 0), ('显冷量 (Kw)', 0, 2), ('潜冷量 (Kw)', 0, 4),
                 ('显热比 (%)', 1, 0), ('除(加)湿量 (Kg)', 1, 2), ('焓差 (KJ/Kg)', 1, 4))
        for text, r, c in pairs:
            ttk.Label(bot, text=text).grid(row=r, column=c, sticky='e', padx=(6, 2), pady=2)
            v = tk.StringVar(value='—')
            ttk.Label(bot, textvariable=v, width=10, anchor='w',
                      font=('Microsoft YaHei', 9, 'bold')).grid(row=r, column=c + 1, sticky='w')
            self.res_vars[text] = v
        ttk.Label(bot, textvariable=self.var_mode, foreground='darkgreen',
                  font=('Microsoft YaHei', 9, 'bold'))\
            .grid(row=0, column=6, rowspan=2, sticky='w', padx=(16, 0))
        bot.columnconfigure(6, weight=1)

        # ---------- 即时计算: 所有输入变量绑定刷新 ----------
        for col in self.cols.values():
            col['header'].trace_add('write', self._on_change)
            col['var_t'].trace_add('write', self._on_change)
            col['known'].trace_add('write', self._on_change)
            for key in KNOWN_PARAMS:
                col['out'][key].trace_add('write', self._on_change)
        self._on_change()

    # ---------- 构建 单列状态点 ----------
    def _build_column(self, parent, r0, c0, name, header, defaults, padx_first=False):
        lp = (14, 2) if padx_first else (0, 2)
        col = {'name': name, 'radios': [], 'data_entries': []}

        def add_label(row, text):
            ttk.Label(parent, text=text).grid(row=row, column=c0, sticky='e', padx=lp, pady=1)

        def add_entry(row, value, classic=False):
            var = tk.StringVar(value=value)
            if classic:                    # 经典 tk.Entry: 支持直接设置底色
                e = tk.Entry(parent, textvariable=var, width=10)
            else:
                e = ttk.Entry(parent, textvariable=var, width=10)
            e.grid(row=row, column=c0 + 1, sticky='w', pady=1)
            col['data_entries'].append(e)
            return var

        # 表头参数: 风量 / 新风百分比 / 大气压 / 出风风量
        add_label(r0, header)
        col['header'] = add_entry(r0, defaults.get(header, ''), classic=True)

        # 干球温度 (必填)
        add_label(r0 + 1, name + '干球温度 (℃)')
        col['var_t'] = add_entry(r0 + 1, defaults.get('干球温度', ''))

        # 单选已知参数 + 输入框
        col['known'] = tk.StringVar(value='湿球温度')
        col['out'] = {}
        for i, key in enumerate(KNOWN_PARAMS):
            rb = ttk.Radiobutton(parent, text=name + key + KNOWN_UNITS[key],
                                 value=key, variable=col['known'])
            rb.grid(row=r0 + 2 + i, column=c0, sticky='w', padx=lp, pady=1)
            col['radios'].append(rb)
            col['out'][key] = add_entry(r0 + 2 + i, defaults.get(key, ''))

        # 仅输出项: 密度 / 机器露点
        add_label(r0 + 7, name + '密度 (Kg/M3)')
        col['out']['密度'] = add_entry(r0 + 7, '')
        add_label(r0 + 8, name + '机器露点 (℃)')
        col['out']['机器露点'] = add_entry(r0 + 8, '')
        return col

    def _sync_out_vol(self, *_, **__):
        """出风风量只读, 自动等于风量 (进风风量)"""
        if '出风' not in self.cols or '室内' not in self.cols:
            return
        v = self.cols['出风']['header']
        if v.get() != self.cols['室内']['header'].get():
            v.set(self.cols['室内']['header'].get())

    def _toggle_auto(self):
        """进风列在自动混合时禁用输入, 并立即刷新"""
        col = self.cols['进风']
        state = 'disabled' if self.var_auto.get() else 'normal'
        for e in col['data_entries'][1:]:        # 跳过表头(大气压)
            e.configure(state=state)
        for rb in col['radios']:
            rb.configure(state=state)
        self._on_change()

    # ---------- 即时刷新 ----------
    def _on_change(self, *_, **__):
        if self._busy:
            return
        self._busy = True
        try:
            self._live_update()
        finally:
            self._busy = False

    def _live_update(self):
        """即时计算并显示四个状态点的全部参数 (不计算冷热量)"""
        p = self._num(self.cols['进风']['header'].get(), '', required=False) or 101.325
        room = self._safe_point(self.cols['室内'], p)
        fresh = self._safe_point(self.cols['新风'], p)

        if self.var_auto.get():
            pct = self._num(self.cols['新风']['header'].get(), '', required=False)
            if room is not None and fresh is not None and pct is not None:
                try:
                    mix = psychro.calc_mix(fresh, room, pct)
                    self.cols['进风']['var_t'].set('%.3f' % mix['干球温度'])
                    self._fill(self.cols['进风'], mix, skip_known=False)
                except ValueError:
                    self._clear_col(self.cols['进风'])
            else:
                self._clear_col(self.cols['进风'])
        else:
            self._safe_point(self.cols['进风'], p)

        self._safe_point(self.cols['出风'], p)

        # 输入已变化, 冷热量结果置为待计算
        self._clear_loads()

    def _safe_point(self, col, p):
        """即时计算单列状态点; 输入无效时清空该列输出并返回 None"""
        try:
            state = self._calc_point(col, p)
            self._fill(col, state)
            return state
        except ValueError:
            self._clear_col(col)
            return None

    # ---------- 计算逻辑 ----------
    @staticmethod
    def _num(s, name, required=True):
        s = (s or '').strip()
        if s == '':
            if required:
                raise ValueError(name + ' 必须输入')
            return None
        try:
            return float(s)
        except ValueError:
            raise ValueError(name + ' 输入无效: ' + s)

    def _calc_point(self, col, p):
        name = col['name']
        t = self._num(col['var_t'].get(), name + '干球温度')
        known = col['known'].get()
        val = self._num(col['out'][known].get(), name + known)
        return psychro.calc_state(t, p, known, val)

    @staticmethod
    def _fill(col, state, skip_known=True):
        """填空显示计算结果 (输入列跳过当前选定的已知参数框, 不干扰输入)"""
        known = col['known'].get()
        for key in OUTPUT_KEYS:
            if skip_known and key == known:
                continue
            col['out'][key].set('%.3f' % state[key])

    @staticmethod
    def _clear_col(col):
        """计算无效时仅清空纯输出项 (密度/机器露点), 不清除用户输入的参数值"""
        col['out']['密度'].set('—')
        col['out']['机器露点'].set('—')

    def _clear_loads(self):
        for v in self.res_vars.values():
            v.set('—')
        self.var_mode.set('')

    def do_calc(self):
        """点击计算: 计算冷热量/显热量等负荷结果 (状态参数已即时显示)"""
        self._busy = True
        try:
            c_room, c_new = self.cols['室内'], self.cols['新风']
            c_mix, c_out = self.cols['进风'], self.cols['出风']

            p = self._num(c_mix['header'].get(), '大气压力', required=False) or 101.325
            room = self._calc_point(c_room, p)
            fresh = self._calc_point(c_new, p)

            if self.var_auto.get():
                pct = self._num(c_new['header'].get(), '新风百分比')
                mix = psychro.calc_mix(fresh, room, pct)
                c_mix['var_t'].set('%.3f' % mix['干球温度'])
            else:
                mix = self._calc_point(c_mix, p)
            out = self._calc_point(c_out, p)

            vol = self._num(c_room['header'].get(), '风量')
            r = psychro.calc_cooling(mix, out, vol)

            q, qs = r['全制冷量'], r['显冷量']
            self.var_mode.set('运行模式: ' + ('制冷 (冷量)' if q >= 0 else '供热 (热量)'))
            self.res_vars['全制冷量 (Kw)'].set('%.3f' % q)
            self.res_vars['显冷量 (Kw)'].set('%.3f' % qs)
            self.res_vars['潜冷量 (Kw)'].set('%.3f' % r['潜冷量'])
            self.res_vars['显热比 (%)'].set(
                '%.1f' % (qs / q * 100.0) if abs(q) > 1e-9 else '—')
            self.res_vars['除(加)湿量 (Kg)'].set('%.3f' % r['除湿量'])
            self.res_vars['焓差 (KJ/Kg)'].set('%.3f' % (mix['比焓'] - out['比焓']))
        except ValueError as e:
            self._clear_loads()
            tk_notice(self, '输入错误', chinese_message(e))
        finally:
            self._busy = False

    def do_clear(self):
        self._busy = True
        try:
            for col in self.cols.values():
                col['header'].set('')
                col['var_t'].set('')
                for v in col['out'].values():
                    v.set('')
            self.cols['进风']['header'].set('101.32')
            self._clear_loads()
        finally:
            self._busy = False

    # ---------- 导出 Excel ----------
    @staticmethod
    def _clean(v):
        t = (v or '').strip()
        return '' if t in ('', '—') else t

    def _collect_rows(self):
        """将当前界面输入与结果整理为二维表"""
        c = self.cols
        rows = [['项目', '室内', '新风', '进风', '出风']]
        rows.append(['风量 (M3/H)', self._clean(c['室内']['header'].get()), '', '', ''])
        rows.append(['新风百分比 (%)', '', self._clean(c['新风']['header'].get()), '', ''])
        rows.append(['大气压 (kPa)', '', '', self._clean(c['进风']['header'].get()), ''])
        rows.append(['出风风量 (M3/H)', '', '', '', self._clean(c['出风']['header'].get())])
        rows.append(['干球温度 (℃)'] + [self._clean(col['var_t'].get()) for col in c.values()])
        for key in OUTPUT_KEYS:
            label = key + KNOWN_UNITS.get(key, OUT_UNITS.get(key, ''))
            rows.append([label] + [self._clean(col['out'][key].get()) for col in c.values()])
        rows.append([])
        rows.append(['机组负荷'])
        for text, v in self.res_vars.items():
            rows.append([text, self._clean(v.get())])
        rows.append(['运行模式', self.var_mode.get().replace('运行模式: ', '')])
        rows.append(['导出时间', datetime.now().strftime('%Y-%m-%d %H:%M:%S')])
        return rows

    def do_export(self):
        rows = self._collect_rows()
        path = filedialog.asksaveasfilename(
            parent=self, title='导出 Excel', defaultextension='.xlsx',
            initialfile='湿空气焓湿计算结果.xlsx', confirmoverwrite=False,
            filetypes=[('Excel 工作簿', '*.xlsx'), ('所有文件', '*.*')])
        if not path:
            return
        if Path(path).exists() and not tk_notice(
                self, '文件已存在', f'{path}\n是否覆盖？', confirm='覆盖'):
            return
        try:
            if export_file_task(self, "导出焓湿结果", "psychrometric_xlsx", path,
                                script=str(Path(__file__).resolve()), rows=rows) is None:
                return
        except (OSError, ValueError) as e:
            tk_notice(self, '导出失败', chinese_message(e))
            return
        tk_notice(self, '导出成功', '已导出到：\n' + path)


if __name__ == '__main__':
    App().mainloop()
