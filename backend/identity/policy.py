"""统一拒绝优先的只读授权规则；属性必须由服务端计算。"""


def can_access(*, active: bool, action_allowed: bool, scope_allowed: bool,
               clearance_allowed: bool, denied: bool, published: bool) -> bool:
    """仅明确满足所有条件才允许；None、字符串等未知值拒绝。"""
    return (active is True and action_allowed is True and scope_allowed is True
            and clearance_allowed is True and denied is False and published is True)
