import GoogleAccount from './GoogleAccount.jsx'

export default function AccountModal({ user, onClose, onSuccess }) {
  return <div className="ov" onClick={(e) => e.target === e.currentTarget && onClose()}>
    <div className="modal authmodal" role="dialog" aria-modal="true" aria-label="Аккаунт">
      <div className="top"><h2>Аккаунт</h2><button className="x" aria-label="Закрыть аккаунт" onClick={onClose}>×</button></div>
      <p className="account-email">{user.email}</p>
      <GoogleAccount user={user} onSuccess={onSuccess} />
    </div>
  </div>
}
