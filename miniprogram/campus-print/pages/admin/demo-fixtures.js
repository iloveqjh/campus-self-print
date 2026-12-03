const devices = [
  { id: 'demo-library', name: '演示图书馆打印点', mode: 'simulator', online: true, paused: false, queue_count: 1 },
  { id: 'demo-hall', name: '演示教学楼打印点', mode: 'simulator', online: true, paused: true, queue_count: 0 },
  { id: 'demo-student-center', name: '演示学生中心打印点', mode: 'simulator', online: false, paused: false, queue_count: 0 }
];

const orders = [
  {
    id: 'demo-print-103', number: 'DEMO-103', device_name: devices[0].name,
    print_status: 'queued', page_count: 3, duplex: false, copies: 1, sheets: 3
  },
  {
    id: 'demo-print-102', number: 'DEMO-102', device_name: devices[1].name,
    print_status: 'needs_confirmation', page_count: 3, duplex: true, copies: 2, sheets: 4,
    feedback: { reason: 'no_output', status: 'open' }
  },
  {
    id: 'demo-print-101', number: 'DEMO-101', device_name: devices[0].name,
    print_status: 'simulated', page_count: 2, duplex: true, copies: 1, sheets: 1
  }
];

module.exports = { devices, orders };
