(function () {
  window.RejectGalleryView = {
    props: ["refreshTick"],
    data: function () {
      return {
        rows: [],
        archive: [],
        quarantine: [],
        readings: null,
        splitError: "",
        busy: false,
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
        const rej = await window.MllpApi.rejects();
        if (rej.status === 200) {
          this.rows = rej.data.rows || [];
        }
        const arc = await window.MllpApi.archive();
        if (arc.status === 200) {
          this.archive = arc.data.rows || [];
        }
        const q = await window.MllpApi.quarantine();
        if (q.status === 200) {
          this.quarantine = q.data.rows || [];
        }
        const sv = await window.MllpApi.splitView();
        if (sv.status === 200 && sv.data && sv.data.readings) {
          this.readings = sv.data.readings;
          this.splitError = "";
        } else {
          this.readings = null;
          this.splitError = "分列读数缺失";
        }
      },
      lampClass: function (key) {
        const r = this.readings && this.readings[key];
        if (!r) {
          return "pill warn";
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
      stateLabel: function (state) {
        const map = { pending: "待拆解", resigned: "已重签", rejected: "已退" };
        return map[state] || state;
      },
      resign: async function (itemId, owner) {
        this.busy = true;
        const res = await window.MllpApi.resign(itemId, owner);
        this.busy = false;
        if (res.data && res.data.report) {
          this.load();
          this.$emit("ingested");
        }
      },
    },
    template: `
    <section class="panel reject-gallery">
      <header>
        <h2>拒收廊 · 拆解廊 · 归档旁路</h2>
        <p class="muted">封存陈单与在途活单分栏展示；归档标志错乱的混列帧进拆解廊，独立版本待核。</p>
      </header>
      <div class="lamps" v-if="readings">
        <span :class="lampClass('sealed')">{{ lampText('sealed', '封存台账') }}</span>
        <span :class="lampClass('live')">{{ lampText('live', '在途落地册') }}</span>
        <span :class="lampClass('split')">{{ lampText('split', '分列齐套') }}</span>
      </div>
      <p v-else class="error-line">{{ splitError || '读数未加载' }}</p>
      <div class="split">
        <div>
          <h3>拒收廊</h3>
          <ul class="timeline">
            <li v-for="row in rows" :key="row.id">
              <strong>{{ row.control_id || '（无控制号）' }}</strong>
              <span>{{ row.reason }}</span>
              <small>{{ row.created_at }}</small>
            </li>
          </ul>
        </div>
        <div>
          <h3>拆解廊（混列帧独立版本）</h3>
          <ul class="timeline">
            <li v-for="row in quarantine" :key="row.id">
              <strong>#{{ row.id }}</strong>
              <span>{{ row.control_id || '（无控制号）' }}</span>
              <span class="pill" :class="row.state==='pending' ? 'bad' : 'ok'">{{ stateLabel(row.state) }} v{{ row.version }}</span>
              <small>{{ row.reason }}</small>
              <div v-if="row.state==='pending'" class="resign-actions">
                <button class="mini" :disabled="busy" @click="resign(row.id, 'live')">核为在途活单</button>
                <button class="mini secondary" :disabled="busy" @click="resign(row.id, 'sealed')">核为封存陈单</button>
              </div>
            </li>
          </ul>
        </div>
      </div>
      <h3>封存台账（sealed 独立视图）</h3>
      <ul class="timeline muted-archive">
        <li v-for="row in archive" :key="row.id">
          {{ row.control_id }} · {{ row.message_type }}
          <small>{{ row.archived_at }}</small>
        </li>
      </ul>
    </section>
    `,
  };
})();
