import tkinter as tk
from tkinter import ttk, messagebox, font
import re


# ─────────────────────────────────────────────
#  PARSER / CONVERTER
# ─────────────────────────────────────────────

def parse_vars(source: str) -> dict[str, str]:
    """Extrai variáveis do bloco %vars ... %"""
    variables: dict[str, str] = {}
    m = re.search(r'%vars(.*?)%', source, re.DOTALL | re.IGNORECASE)
    if not m:
        return variables
    for line in m.group(1).splitlines():
        line = line.strip()
        if not line:
            continue
        # Ex:  $dataVendaInicio ={:d: Data Venda Inicial;;S}
        vm = re.match(r'\$(\w+)\s*=\s*\{:([^:]+):\s*([^;]+).*?\}', line)
        if vm:
            var_name  = vm.group(1)
            var_type  = vm.group(2).strip()   # d, s, n …
            var_label = vm.group(3).strip()
            variables[var_name] = {'type': var_type, 'label': var_label}
    return variables


def extract_query_blocks(source: str) -> list[str]:
    """
    Retorna a lista de blocos SQL delimitados por '#'.
    Um bloco vazio (duas # seguidas ou # no início/fim) é descartado.
    """
    # Remove o bloco %vars...%
    source = re.sub(r'%vars.*?%', '', source, flags=re.DOTALL | re.IGNORECASE)

    # Divide pelo delimitador '#'
    parts = re.split(r'^\s*#\s*$', source, flags=re.MULTILINE)
    blocks = []
    for p in parts:
        stripped = p.strip()
        if stripped:
            blocks.append(stripped)
    return blocks


def convert(source: str, schema: str = 'meu_banco') -> str:
    """
    Converte o SQL proprietário do ERP para MySQL padrão.

    Regras aplicadas
    ────────────────
    1. Bloco %vars … % → comentário descritivo dos parâmetros.
    2. Cada bloco entre '#' → CREATE TEMPORARY TABLE tmp_N AS ( … ).
       - [banco] é substituído por `schema`.
       - [tabela]  → tmp_1  (primeira tabela temporária gerada)
       - [tabela2] → tmp_2
       - [tabela3] → tmp_3  … e assim por diante.
    3. [$variavel] → marcador de parâmetro :variavel (estilo SQLAlchemy/prepared).
    4. Último bloco → SELECT final (sem CREATE TEMPORARY TABLE).
    5. Comentários /* … */ e -- … são preservados.
    """

    # ── 1. Variáveis ──────────────────────────────────────────────────────
    variables = parse_vars(source)
    var_comment_lines = []
    if variables:
        var_comment_lines.append("-- ╔══════════════════════════════════════╗")
        var_comment_lines.append("-- ║  PARÂMETROS DO RELATÓRIO             ║")
        var_comment_lines.append("-- ╚══════════════════════════════════════╝")
        for name, info in variables.items():
            tipo_map = {'d': 'DATE', 's': 'VARCHAR', 'n': 'NUMERIC', 'i': 'INT'}
            tipo = tipo_map.get(info['type'], info['type'].upper())
            var_comment_lines.append(
                f"-- @{name}  ({tipo})  →  {info['label']}"
            )
        var_comment_lines.append("--")
        var_comment_lines.append(
            "-- Substitua os marcadores :nome_variavel pelos valores desejados."
        )
        var_comment_lines.append("")

    # ── 2. Blocos de query ────────────────────────────────────────────────
    blocks = extract_query_blocks(source)

    if not blocks:
        return "-- Nenhum bloco SQL encontrado."

    # Mapeamento: [tabela] → tmp_1, [tabela2] → tmp_2, [tabela3] → tmp_3 …
    # O índice da tabela temporária corresponde à ORDER dos blocos (1-based),
    # exceto o último bloco que é a query final.
    num_temp = len(blocks) - 1   # quantas tabelas temporárias existem

    def replace_table_refs(sql: str, current_block_index: int) -> str:
        """
        Substitui [tabelaN] pelos nomes tmp_N gerados anteriormente.
        [tabela]  → tmp_1
        [tabela2] → tmp_2
        [tabelaN] → tmp_N
        """
        # [tabela] sem número → tmp_1
        sql = re.sub(r'\[tabela\]', 'tmp_1', sql, flags=re.IGNORECASE)
        # [tabela2], [tabela3] …
        def repl(m):
            n = m.group(1)
            return f'tmp_{n}'
        sql = re.sub(r'\[tabela(\d+)\]', repl, sql, flags=re.IGNORECASE)
        return sql

    def replace_vars(sql: str) -> str:
        """[$var] → :var"""
        return re.sub(r'\[\$(\w+)\]', r':\1', sql)

    def replace_schema(sql: str) -> str:
        """[banco]. → `schema`."""
        return re.sub(r'\[banco\]\.', f'`{schema}`.', sql, flags=re.IGNORECASE)

    def format_block(sql: str, index: int) -> str:
        sql = replace_schema(sql)
        sql = replace_table_refs(sql, index)
        sql = replace_vars(sql)
        return sql.strip()

    output_parts: list[str] = []

    # Cabeçalho de variáveis
    if var_comment_lines:
        output_parts.append('\n'.join(var_comment_lines))

    # DROP das temporárias (limpeza idempotente)
    if num_temp > 0:
        drops = []
        drops.append("-- ── Limpeza de tabelas temporárias (caso existam) ──────────────────────")
        for i in range(1, num_temp + 1):
            drops.append(f"DROP TEMPORARY TABLE IF EXISTS tmp_{i};")
        drops.append("")
        output_parts.append('\n'.join(drops))

    # Cada bloco (menos o último) vira CREATE TEMPORARY TABLE
    for i, block in enumerate(blocks[:-1], start=1):
        formatted = format_block(block, i)
        header = f"-- ════════════════════════════════════════════════════════\n" \
                 f"-- Tabela temporária {i}: tmp_{i}\n" \
                 f"-- ════════════════════════════════════════════════════════"
        stmt = (
            f"{header}\n"
            f"CREATE TEMPORARY TABLE tmp_{i} AS (\n"
            f"{_indent(formatted)}\n"
            f");\n"
        )
        output_parts.append(stmt)

    # Último bloco = SELECT final
    last = format_block(blocks[-1], len(blocks))
    output_parts.append(
        "-- ════════════════════════════════════════════════════════\n"
        "-- Query final\n"
        "-- ════════════════════════════════════════════════════════\n"
        + last + ";"
    )

    return '\n'.join(output_parts)


def _indent(sql: str, spaces: int = 4) -> str:
    pad = ' ' * spaces
    return '\n'.join(pad + line if line.strip() else line
                     for line in sql.splitlines())


# ─────────────────────────────────────────────
#  INTERFACE TKINTER
# ─────────────────────────────────────────────

class App(tk.Tk):
    # Paleta de cores
    BG         = '#12131a'
    PANEL      = '#1c1e2b'
    BORDER     = '#2a2d3e'
    ACCENT     = '#4f8cff'
    ACCENT2    = '#7c5cfc'
    SUCCESS    = '#3dd68c'
    TEXT       = '#e4e6f0'
    TEXT_DIM   = '#6b7280'
    MONO_FG    = '#c9d1d9'
    MONO_BG    = '#161b22'
    HEADER_BG  = '#0f1117'

    def __init__(self):
        super().__init__()
        self.title('ERP → MySQL Converter')
        self.configure(bg=self.BG)
        self.geometry('1280x820')
        self.minsize(900, 600)

        self._build_fonts()
        self._build_styles()
        self._build_ui()

    # ── Fontes ──────────────────────────────────────────────────────────
    def _build_fonts(self):
        self.font_ui    = font.Font(family='Segoe UI', size=10)
        self.font_title = font.Font(family='Segoe UI', size=13, weight='bold')
        self.font_label = font.Font(family='Segoe UI', size=9)
        self.font_mono  = font.Font(family='Consolas', size=10)
        self.font_btn   = font.Font(family='Segoe UI', size=10, weight='bold')
        self.font_badge = font.Font(family='Segoe UI', size=8, weight='bold')

    # ── ttk Styles ──────────────────────────────────────────────────────
    def _build_styles(self):
        s = ttk.Style(self)
        s.theme_use('clam')

        s.configure('TFrame',      background=self.BG)
        s.configure('Panel.TFrame', background=self.PANEL)

        s.configure('TLabel',
                    background=self.BG,
                    foreground=self.TEXT,
                    font=self.font_ui)

        s.configure('Dim.TLabel',
                    background=self.BG,
                    foreground=self.TEXT_DIM,
                    font=self.font_label)

        s.configure('Title.TLabel',
                    background=self.HEADER_BG,
                    foreground=self.TEXT,
                    font=self.font_title)

        s.configure('Schema.TEntry',
                    fieldbackground=self.MONO_BG,
                    foreground=self.ACCENT,
                    insertcolor=self.TEXT,
                    font=self.font_mono,
                    borderwidth=0,
                    relief='flat')

        s.configure('TScrollbar',
                    background=self.BORDER,
                    troughcolor=self.PANEL,
                    borderwidth=0,
                    arrowsize=12)

    # ── UI ──────────────────────────────────────────────────────────────
    def _build_ui(self):
        # ── Cabeçalho ──
        header = tk.Frame(self, bg=self.HEADER_BG, height=56)
        header.pack(fill='x')
        header.pack_propagate(False)

        tk.Label(header,
                 text='⚡  ERP SQL  →  MySQL',
                 bg=self.HEADER_BG, fg=self.TEXT,
                 font=self.font_title).pack(side='left', padx=20, pady=14)

        tk.Label(header,
                 text='Conversor de sintaxe proprietária para MySQL padrão',
                 bg=self.HEADER_BG, fg=self.TEXT_DIM,
                 font=self.font_label).pack(side='left', padx=0, pady=14)

        # ── Barra de opções ──
        opt_bar = tk.Frame(self, bg=self.BORDER, height=1)
        opt_bar.pack(fill='x')

        opt_frame = tk.Frame(self, bg=self.BG)
        opt_frame.pack(fill='x', padx=16, pady=(10, 6))

        tk.Label(opt_frame,
                 text='Schema do banco:',
                 bg=self.BG, fg=self.TEXT_DIM,
                 font=self.font_label).pack(side='left', padx=(0, 6))

        self.schema_var = tk.StringVar(value='meu_banco')
        schema_entry = tk.Entry(opt_frame,
                                textvariable=self.schema_var,
                                bg=self.MONO_BG, fg=self.ACCENT,
                                insertbackground=self.TEXT,
                                relief='flat', bd=4,
                                font=self.font_mono,
                                width=22)
        schema_entry.pack(side='left')

        # Botão converter
        self.btn_convert = tk.Button(opt_frame,
                                     text='▶  Converter',
                                     command=self._convert,
                                     bg=self.ACCENT, fg='#ffffff',
                                     activebackground=self.ACCENT2,
                                     activeforeground='#ffffff',
                                     relief='flat', bd=0,
                                     padx=18, pady=5,
                                     cursor='hand2',
                                     font=self.font_btn)
        self.btn_convert.pack(side='left', padx=(16, 0))

        # Botão copiar saída
        self.btn_copy = tk.Button(opt_frame,
                                  text='📋  Copiar MySQL',
                                  command=self._copy_output,
                                  bg=self.PANEL, fg=self.TEXT,
                                  activebackground=self.BORDER,
                                  activeforeground=self.TEXT,
                                  relief='flat', bd=0,
                                  padx=14, pady=5,
                                  cursor='hand2',
                                  font=self.font_btn)
        self.btn_copy.pack(side='left', padx=(8, 0))

        # Botão limpar
        tk.Button(opt_frame,
                  text='✕  Limpar',
                  command=self._clear,
                  bg=self.PANEL, fg=self.TEXT_DIM,
                  activebackground=self.BORDER,
                  activeforeground=self.TEXT,
                  relief='flat', bd=0,
                  padx=14, pady=5,
                  cursor='hand2',
                  font=self.font_btn).pack(side='left', padx=(8, 0))

        # Status badge
        self.status_var = tk.StringVar(value='')
        self.status_lbl = tk.Label(opt_frame,
                                   textvariable=self.status_var,
                                   bg=self.BG, fg=self.SUCCESS,
                                   font=self.font_badge)
        self.status_lbl.pack(side='right', padx=8)

        # ── Painéis de texto (lado a lado) ──
        sep = tk.Frame(self, bg=self.BORDER, height=1)
        sep.pack(fill='x')

        pane = tk.PanedWindow(self,
                              orient='horizontal',
                              bg=self.BORDER,
                              sashwidth=4,
                              sashrelief='flat')
        pane.pack(fill='both', expand=True, padx=0, pady=0)

        # — Esquerda: entrada —
        left_wrap = tk.Frame(pane, bg=self.BG)
        pane.add(left_wrap, minsize=300, stretch='always')

        tk.Label(left_wrap,
                 text='  SQL do ERP  (cole aqui)',
                 bg=self.PANEL, fg=self.TEXT_DIM,
                 font=self.font_badge,
                 anchor='w').pack(fill='x', ipady=5)

        self.input_box = self._make_text(left_wrap, self.MONO_BG, '#a8d8ea')
        self.input_box.pack(fill='both', expand=True)

        # — Direita: saída —
        right_wrap = tk.Frame(pane, bg=self.BG)
        pane.add(right_wrap, minsize=300, stretch='always')

        tk.Label(right_wrap,
                 text='  MySQL gerado',
                 bg=self.PANEL, fg=self.TEXT_DIM,
                 font=self.font_badge,
                 anchor='w').pack(fill='x', ipady=5)

        self.output_box = self._make_text(right_wrap, self.MONO_BG, self.MONO_FG)
        self.output_box.pack(fill='both', expand=True)
        self.output_box.config(state='disabled')

        # Atalho de teclado
        self.bind('<Control-Return>', lambda e: self._convert())
        self.bind('<Control-c>', lambda e: None)   # não interceptar cópia normal

    def _make_text(self, parent, bg, fg) -> tk.Text:
        frame = tk.Frame(parent, bg=bg)
        frame.pack(fill='both', expand=True)

        sb_y = tk.Scrollbar(frame, orient='vertical',
                            bg=self.BORDER, troughcolor=self.PANEL)
        sb_x = tk.Scrollbar(frame, orient='horizontal',
                            bg=self.BORDER, troughcolor=self.PANEL)
        sb_y.pack(side='right',  fill='y')
        sb_x.pack(side='bottom', fill='x')

        t = tk.Text(frame,
                    bg=bg, fg=fg,
                    insertbackground=self.TEXT,
                    selectbackground=self.ACCENT,
                    selectforeground='#ffffff',
                    relief='flat', bd=10,
                    font=self.font_mono,
                    wrap='none',
                    yscrollcommand=sb_y.set,
                    xscrollcommand=sb_x.set,
                    undo=True,
                    tabs=('4c',))
        t.pack(fill='both', expand=True)

        sb_y.config(command=t.yview)
        sb_x.config(command=t.xview)
        return t

    # ── Ações ────────────────────────────────────────────────────────────
    def _convert(self):
        source = self.input_box.get('1.0', 'end').strip()
        if not source:
            messagebox.showwarning('Entrada vazia',
                                   'Cole o SQL do ERP no painel esquerdo.')
            return

        schema = self.schema_var.get().strip() or 'meu_banco'

        try:
            result = convert(source, schema)
            self.output_box.config(state='normal')
            self.output_box.delete('1.0', 'end')
            self.output_box.insert('1.0', result)
            self.output_box.config(state='disabled')

            # Contar tabelas temporárias geradas
            n_tmp = result.count('CREATE TEMPORARY TABLE')
            self.status_var.set(f'✔  {n_tmp} temp table(s) gerada(s)')
            self.status_lbl.config(fg=self.SUCCESS)

        except Exception as exc:
            messagebox.showerror('Erro na conversão', str(exc))

    def _copy_output(self):
        content = self.output_box.get('1.0', 'end').strip()
        if not content:
            messagebox.showinfo('Nada a copiar', 'Realize a conversão primeiro.')
            return
        self.clipboard_clear()
        self.clipboard_append(content)
        self.status_var.set('📋  Copiado!')
        self.status_lbl.config(fg=self.ACCENT)
        self.after(2000, lambda: self.status_var.set(''))

    def _clear(self):
        self.input_box.delete('1.0', 'end')
        self.output_box.config(state='normal')
        self.output_box.delete('1.0', 'end')
        self.output_box.config(state='disabled')
        self.status_var.set('')


# ─────────────────────────────────────────────
if __name__ == '__main__':
    app = App()
    app.mainloop()
