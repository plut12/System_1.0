/** 产品扩展能力状态；available=false 时界面应显示未接入。 */
export interface ExtensionCapability {
  module: 'rag' | 'skill' | 'agent'
  available: boolean
  status: 'reserved' | 'available'
  contract_version: string
}
