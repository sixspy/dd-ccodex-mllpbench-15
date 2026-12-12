(function () {
  window.InboundHallView = {
    props: ["tokenReady"],
    emits: ["ingested"],
    data: function () {
      return {
        payload: "",
        facility: "LAB",
        busy: false,
        lastReport: null,
        hexPreview: "",
        queue: null,
        mlArc15: null,
      };
    },
    mounted: function () {
      this.refreshQueue();
    },
    methods: {
      refreshQueue: async function () {
        const res = await window.MllpApi.queueStats();
        if (res.status === 200) {
          this.queue = res.data;
        }
      },
      submit: async function () {
        if (!this.payload.trim()) {
          return;
        }
        this.busy = true;
        const res = await window.MllpApi.ingestText(this.payload, this.facility);
        this.busy = false;
        if (res.status === 200 && res.data.report) {
          this.lastReport = res.data.report;
          this.$emit("ingested");
          this.refreshQueue();
        }
      },
      loadSample: async function () {
        this.busy = true;
        const res = await window.MllpApi.ingestSample();
        this.busy = false;
        if (res.data && res.data.payload_text) {
          this.payload = res.data.payload_text;
          this.lastReport = res.data.report;
          this.$emit("ingested");
          this.refreshQueue();
        }
      },
      loadMlArc15: async function () {
        this.busy = true;
        const res = await window.MllpApi.ingestSampleMlArc15();
        this.busy = false;
        if (res.data && res.data.results) {
          this.mlArc15 = res.data.results;
          this.$emit("ingested");
          this.refreshQueue();
        }
      },
      arcStatus: function (label) {
        const r = this.mlArc15 && this.mlArc15[label];
        if (!r) {
          return "";
        }
        if (r.ok === false) {
          return "样本缺失";
        }
        const rep = (r.reports || [])[0] || {};
        return rep.status + (rep.quarantine_id ? " · 拆解廊#" + rep.quarantine_id : "");
      },
    },
    template: `
    <section class="panel inbound-hall">
      <header>
        <h2>入站大厅</h2>
        <p class="muted">粘贴 HL7 文本或加载样本 ORU，经 MLLP 逻辑落册。</p>
      </header>
      <div class="queue-banner" v-if="queue">
        在途深度：{{ queue.depth }}
        <span :class="queue.soft_green ? 'pill ok' : 'pill warn'">软阈 {{ queue.soft_limit }}</span>
      </div>
      <label>发送设施</label>
      <select v-model="facility">
        <option value="LAB">检验 LAB</option>
        <option value="REG">挂号 REG</option>
        <option value="RIS">放射 RIS</option>
      </select>
      <label>HL7 载荷</label>
      <textarea v-model="payload" rows="12" placeholder="MSH|..."></textarea>
      <div class="actions">
        <button :disabled="busy" @click="submit">提交入站</button>
        <button class="secondary" :disabled="busy" @click="loadSample">注入样本 ORU</button>
        <button class="secondary" :disabled="busy" @click="loadMlArc15">注入 ML-ARC-15 混列样本</button>
      </div>
      <div v-if="lastReport" class="report-box">
        <h3>最近报告</h3>
        <p>控制号：{{ lastReport.control_id }}</p>
        <p>状态：{{ lastReport.status }}</p>
        <p>问题：{{ $root.fmtIssues(lastReport.issues) }}</p>
      </div>
      <div v-if="mlArc15" class="report-box warn-line">
        <h3>ML-ARC-15 混列复现</h3>
        <p>拼接帧（封存+在途）：{{ arcStatus('concat') }}</p>
        <p>归档标志错译帧：{{ arcStatus('flagcorrupt') }}</p>
        <p class="muted">混列帧只进拆解廊，在途落地册与封存册零写入；请到拒收廊核对并重签归属。</p>
      </div>
    </section>
    `,
  };
})();
