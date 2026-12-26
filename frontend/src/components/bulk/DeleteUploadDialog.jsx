import ActionDialog from '@/components/ui/ActionDialog'
import { formatDateTimeShortIST } from '@/utils/dateUtils'

export default function DeleteUploadDialog({ fileName, createdAt, onDismiss, onConfirm }) {
  return <ActionDialog title="Delete upload?" actionLabel="Delete upload"
    subject={fileName} detail={createdAt && 'Uploaded ' + formatDateTimeShortIST(createdAt) + ' IST'}
    message="This will permanently delete the original file, saved results, retries, upload notifications and addresses found only in this upload. This action cannot be undone."
    kept="Addresses shared with other uploads will be kept."
    onDismiss={onDismiss} onConfirm={onConfirm}/>
}
