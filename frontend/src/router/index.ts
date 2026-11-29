import { createRouter, createWebHistory } from 'vue-router'

import DeliveryConsole from '@/views/DeliveryConsole.vue'
import Overview from '@/views/Overview.vue'
import WorkbenchView from '@/views/WorkbenchView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'overview', component: Overview },
    // 发运交付使用专用的箱级签收工作台（装车/幂等签收/补装竞争/退回/关单核销）。
    { path: '/shipment_honey', name: 'delivery-console', component: DeliveryConsole },
    { path: '/:moduleKey', name: 'module', component: WorkbenchView, props: true },
  ],
})

export default router
