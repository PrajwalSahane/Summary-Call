import { createContext, useContext } from 'react'

export const TallyContext = createContext(null)
export const ThemeContext = createContext(null)
export const UploadContext = createContext(null)
export const useUploads = () => useContext(UploadContext)
export const ToastContext = createContext(null)

export function useTally() {
    const context = useContext(TallyContext)
    if (!context) throw new Error('useTally must be used inside <TallyProvider>')
    return context
}
export const useTheme = () => useContext(ThemeContext)
export const useToast = () => useContext(ToastContext)
