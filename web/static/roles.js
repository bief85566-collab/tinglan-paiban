/* 两种身份能做什么、不能做什么。登录页和工作台共用这一份，和后台的权限检查一一对应。 */
window.ROLE_INFO = {
  manager: {
    name: '店长',
    tagline: '负责排班和拍板',
    can: [
      '导入每周预约表',
      '按“先约先得”排出班表草稿',
      '处理排班缺口：换人、交给客服问顾客改约、顺延或不接',
      '用 AI 助手处理请假、加约、迟到、工位不可用，并选定方案',
      '核对后发布新版本（不发布，员工看不到改动）',
      '查看留痕记录、下载各版本班表',
    ],
    cannot: [
      '接顾客电话、发改约通知、记录顾客选了哪个时段（由客服做，记下就排进草稿）',
    ],
  },
  staff: {
    name: '客服',
    tagline: '负责联系顾客',
    can: [
      '查看待发送的改约通知，一键复制通知内容',
      '先联系顾客（发通知或打电话），点“已联系顾客”，再记顾客怎么说',
      '记录顾客选了哪个时段、都不方便、愿意候补或说了方便的时间（顾客同意的记下就排进草稿）',
      '用客服助手（客服首页）：直接说“A0044 打过电话了，顾客选第 2 个”，或问“这单为什么要改约”“通知怎么写”',
      '查看班表、缺口和留痕记录（只能看）',
    ],
    cannot: [
      '导入预约表、排班、处理缺口',
      '使用 AI 助手调整班表',
      '发布新版本',
    ],
  },
};
window.roleInfoHtml = function (role) {
  const r = window.ROLE_INFO[role];
  if (!r) return '';
  const li = (a, cls) => a.map((t) => `<li class="${cls}">${t}</li>`).join('');
  return `<div class="perm"><div class="perm-col"><div class="perm-h ok">可以做</div><ul>${li(r.can, 'ok')}</ul></div>
    <div class="perm-col"><div class="perm-h no">不能做</div><ul>${li(r.cannot, 'no')}</ul></div></div>`;
};
