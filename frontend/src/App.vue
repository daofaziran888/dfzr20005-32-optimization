<template>
  <div class="app-shell">
    <aside class="app-side">
      <h1 class="app-title">智慧蜂场采蜜管理平台</h1>
      <nav class="nav-list">
        <RouterLink v-for="item in navItems" :key="item.path" :to="item.path" class="nav-item">
          {{ item.label }}
        </RouterLink>
      </nav>
    </aside>
    <main class="app-main">
      <header class="app-head">
        <span class="head-desc">蜂农、采蜜队长和品控员共同管理蜂场选址、蜂群迁移与蜂蜜采收，确保每一批次蜂蜜从蜜源到灌装全程可追踪。</span>
        <span class="head-user">当前值班：应用开发组</span>
      </header>
      <RouterView />
    </main>
  </div>
</template>

<script setup lang="ts">
const navItems = [{ label: "运营概览", path: "/" }, { label: "蜂场选址", path: "/apiary_site" }, { label: "蜂群管理", path: "/colony" }, { label: "转场调度", path: "/migration" }, { label: "花期监测", path: "/floral_period" }, { label: "病害防治", path: "/disease_ctrl" }, { label: "蜂蜜采收", path: "/honey_extract" }, { label: "过滤工段", path: "/filter_station" }, { label: "浓缩工序", path: "/concentrate" }, { label: "蜂蜜调配", path: "/blending_honey" }, { label: "灌装产线", path: "/filling_line" }, { label: "标签审核", path: "/label_design" }, { label: "质量检测", path: "/quality_lab" }, { label: "成品仓储", path: "/warehouse_honey" }, { label: "溯源批次", path: "/trace_honey" }, { label: "有机认证", path: "/cert_organic" }, { label: "发运交付·签收工作台", path: "/shipment_honey" }, { label: "客诉反馈", path: "/customer_fb" }, { label: "设备维护", path: "/equip_maint" }]
</script>
