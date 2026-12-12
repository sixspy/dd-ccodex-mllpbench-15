(function () {
  window.LedgerDeckView = {
    props: ["refreshTick"],
    data: function () {
      return {
        rows: [],
        sealedRows: [],
        filter: "",
        loading: false,
        readings: null,
        splitError: "",
      };
    },
    watch: {
      refreshTick: function () {
        this.load();
      },
    },
    mounted: function () {
      this.load();
    },
    methods: {
      load: async function () {
        this.loading = true;
        const res = await window.MllpApi.messages();
        // 落地册只读 live 类目；封存陈单不得在此视图出现。
        if (res.status === 200) {
          this.rows = (res.data.rows || []).filter(function (row) {
            return (row.ledger_class || "live") === "live";
          });
        }
        const arc = await window.MllpApi.archive();
        if (arc.status === 200) {
          this.sealedRows = (arc.data.rows || []).filter(function (row) {
            return (row.ledger_class || "sealed") === "sealed";
          });
        }
        // 三处读数同源：从 /api/split_view 取，任何一处缺失即判假绿。
        const sv = await window.MllpApi.splitView();
        if (sv.status === 200 && sv.data && sv.data.readings) {
          this.readings = sv.data.readings;
          this.splitError = "";
        } else {
          this.readings = null;
          this.splitError = "分列读数缺失";
        }
        this.loading = false;
      },
      lampClass: function (key) {
        const r = this.readings && this.readings[key];
        if (!r) {
          return "pill warn"; // 读数缺失不得显示为绿
        }
        return r.green ? "pill ok" : "pill bad";
      },
      lampText: function (key, label) {
        const r = this.readings && this.readings[key];
        if (!r) {
          return label + "（无读数·假绿）";
        }
        return label + (r.green ? "✓" : "✗");
      },
      filteredRows: function () {
        const q = this.filter.trim().toLowerCase();
        if (!q) {
          return this.rows;
        }
        return this.rows.filter(function (row) {
          return (
            String(row.control_id).toLowerCase().includes(q) ||
            String(row.message_type).toLowerCase().includes(q)
          );
        });
      },
    },
    template: `
    <section class="panel ledger-deck">
      <header>
        <h2>落地册甲板</h2>
        <input v-model="filter" placeholder="按控制号或消息类型筛选" />
      </header>
      <div class="lamps" v-if="readings">
        <span :class="lampClass('sealed')">{{ lampText('sealed', '封存台账') }}</span>
        <span :class="lampClass('live')">{{ lampText('live', '在途落地册') }}</span>
        <span :class="lampClass('split')">{{ lampText('split', '分列齐套') }}</span>
      </div>
      <p v-else class="error-line">{{ splitError || '读数未加载' }}</p>
      <h3>在途/已落地（live 册）</h3>
      <table>
        <thead>
          <tr><th>ID</th><th>控制号</th><th>类型</th><th>状态</th><th>归属</th><th>路由</th><th>字节</th></tr>
        </thead>
        <tbody>
          <tr v-for="row in filteredRows()" :key="row.id">
            <td>{{ row.id }}</td>
            <td>{{ row.control_id }}</td>
            <td>{{ row.message_type }}</td>
            <td><span class="pill">{{ row.status_label || row.status }}</span></td>
            <td><span class="pill">{{ row.ledger_class || 'live' }}</span></td>
            <td>{{ row.route_profile }}</td>
            <td>{{ row.byte_size }}</td>
          </tr>
        </tbody>
      </table>
      <h3>封存台账（sealed 册，独立视图）</h3>
      <ul class="timeline muted-archive">
        <li v-for="row in sealedRows" :key="row.id">
          {{ row.control_id }} · {{ row.message_type }}
          <span class="pill">{{ row.ledger_class || 'sealed' }}</span>
          <small>{{ row.archived_at }}</small>
        </li>
      </ul>
      <p v-if="loading" class="muted">加载中…</p>
    </section>
    `,
  };
})();
