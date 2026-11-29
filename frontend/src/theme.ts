// 定义工作台的 Naive UI 主题覆盖值，使组件与系统配色和排版一致。
import type { GlobalThemeOverrides } from 'naive-ui'

// 这些值与 styles/tokens.css 保持一致；组件主题变量还会传递到
// 挂载在应用框架外部的 Naive UI 浮层。
export const oceanTheme: GlobalThemeOverrides = {
  common: {
    primaryColor: '#1761C5', primaryColorHover: '#2475DC', primaryColorPressed: '#114EAA',
    primaryColorSuppl: '#1761C5', successColor: '#157457', warningColor: '#8A5B0C', errorColor: '#BB3D42',
    infoColor: '#1761C5', bodyColor: '#FFFFFF', cardColor: '#FFFFFF', modalColor: '#FFFFFF',
    popoverColor: '#FFFFFF', tableColor: '#FFFFFF', inputColor: '#FFFFFF', actionColor: '#F2F6FC',
    textColorBase: '#172B43', textColor1: '#172B43', textColor2: '#344B64', textColor3: '#526780',
    placeholderColor: '#60738A', placeholderColorDisabled: '#8796A8', textColorDisabled: '#8796A8',
    borderColor: '#CCD8E7', dividerColor: '#E4EBF3', hoverColor: '#EAF2FC',
    closeIconColor: '#526780', closeIconColorHover: '#172B43',
    borderRadius: '9px', fontFamily: 'var(--font-ui)',
    boxShadow1: '0 8px 24px #173b6412', boxShadow2: '0 14px 48px #173b641a',
  },
  Button: {
    textColorPrimary: '#FFFFFF', textColorHoverPrimary: '#FFFFFF',
    textColorPressedPrimary: '#FFFFFF', textColorFocusPrimary: '#FFFFFF',
    textColorSuccess: '#FFFFFF', textColorWarning: '#FFFFFF', textColorError: '#FFFFFF',
    textColorInfo: '#FFFFFF', textColorHoverSuccess: '#FFFFFF', textColorHoverWarning: '#FFFFFF',
    textColorHoverError: '#FFFFFF', textColorHoverInfo: '#FFFFFF',
  },
  Input: { colorFocus: '#FFFFFF', boxShadowFocus: '0 0 0 2px #2178df1a' },
  Card: { borderColor: '#CCD8E7', borderRadius: '14px' },
  Switch: { buttonColor: '#FFFFFF', railColor: '#B5C4D7' },
  Tabs: { tabTextColorActiveLine: '#1761C5', barColor: '#1761C5' },
  Dropdown: { optionColorHover: '#EAF2FC', optionTextColor: '#344B64', optionTextColorHover: '#172B43' },
}
