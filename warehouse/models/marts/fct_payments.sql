select
    p.payment_id,
    p.order_id,
    p.paid_at,
    p.amount,
    p.method,
    p.paid_at - o.order_date as days_to_pay
from {{ ref('stg_payments') }} p
join {{ ref('stg_orders') }} o on o.order_id = p.order_id
